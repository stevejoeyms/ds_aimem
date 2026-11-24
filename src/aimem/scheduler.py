"""同步：幂等、可重复调用（设计给 harness / 任务计划程序随便谁调）。

- 按文件 size+mtime 跳过未变文件（追加中的会话会重解析，确定性 ID 保证不重复）；
- 规则提取前置；LLM 补充提取可选（content_hash 防重、失败只记录不炸 sync）；
- 收尾：邮件增量（可选）、每日备份（可选）、实体归一 + 重建派生图谱；
- digest：批量变更前强制快照 + 全自动生效 + 近似/归一去重 + 矛盾挂起（只登记不裁决）。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from . import backup, graph
from .candidates import extract_candidates
from .config import Config
from .db import connect, init_db
from .extract.base import scope_from_path
from .extract.registry import discover_files, file_fingerprint, parse_session
from .ledger import MemoryStore
from .util import clip, content_hash, now_iso

AI_LOG_SOURCES = {"claude_code", "codex", "qoder", "qoder_cn", "kiro",
                  "generic_jsonl", "generic_md", "generic_xlsx",
                  "dsh", "vscode_copilot", "metabuddy", "copilot_cli"}
DOC_SOURCES = {"generic_md", "generic_xlsx"}

# 单值谓词：同 scope 出现多个不相似值才挂起矛盾。只有身份是真正单值
# （决策随时间自然共存，不算矛盾）；每组限对数防止 O(n^2) 爆表。
SINGLE_VALUE_PREDICATES = ("身份",)
MAX_CONFLICT_PAIRS_PER_GROUP = 10


def _process_session(store, conn, session, source, key, stat, cfg, batch_id,
                      llm_ok, llm_tasks=None):
    stat["messages"] += len(session.messages)
    if source in DOC_SOURCES:
        if not session.project:
            session.project = key
        if not session.scope or session.scope == "global":
            session.scope = scope_from_path(key)
    for m in session.human_messages:
        store.add_evidence(kind="session_message", source_type=source,
                           source_id=key, locator=m.locator, speaker="user",
                           ts=m.ts, excerpt=m.text,
                           content_hash=content_hash(m.text))
    drafts = extract_candidates(session)
    if source in DOC_SOURCES and session.human_messages:
        title = session.meta.get("title") or Path(key).stem
        drafts.append({
            "predicate": "文档",
            "value": clip("%s：%s" % (title, session.human_messages[0].text), 200),
            "confidence": 0.6, "scope": session.scope or "global",
            "project": session.project, "source_type": source,
            "source_id": key, "locator": "doc", "ts": "",
            "excerpt": clip(session.human_messages[0].text, 400),
        })
    for d in drafts:
        eid = store.add_evidence(kind="session_message", source_type=source,
                                 source_id=key, locator=d["locator"],
                                 speaker="user", ts=d["ts"], excerpt=d["excerpt"],
                                 content_hash=content_hash(d["excerpt"]))
        auto = (source in AI_LOG_SOURCES
                and d["confidence"] >= cfg.auto_promote_threshold)
        _, inserted, _ = store.add_memory(
            subject="user", predicate=d["predicate"], value=d["value"],
            scope=d["scope"], project=d["project"],
            status="active" if auto else "candidate",
            confidence=d["confidence"], source_type=source,
            source_id=d["source_id"], note="auto" if auto else None,
            evidence_id=eid, batch_id=batch_id,
            extractor_version="rules-v1")
        stat["candidates"] += 1
        stat["inserted"] += int(inserted)
    for tool, n in session.tool_counts.items():
        conn.execute(
            "INSERT INTO tool_use_stat(path, project, tool, source, uses)"
            " VALUES(?,?,?,?,?)"
            " ON CONFLICT(path, tool) DO UPDATE SET uses=excluded.uses",
            (key, session.scope or "global", tool, source, int(n)))
    # LLM 补充提取：只收集任务，sync 尾部线程池并发跑（HTTP 并发 + 写库串行）
    if llm_ok and session.human_messages and llm_tasks is not None:
        text = "\n".join(m.text for m in session.human_messages)
        if text.strip():
            llm_tasks.append((source, key, text, session.project,
                              session.scope or "global", batch_id))


def _sync_email(cfg, store, backend_factory=None) -> dict:
    """邮件增量（最小实现）：已入库的 entry_id 跳过；COM/Outlook 不可用静默跳过。"""
    ecfg = cfg.email or {}
    if not ecfg.get("sync_enabled", True):
        return {"status": "disabled"}
    if backend_factory is None:
        from .email.outlook_com import OutlookCOMBackend
        backend_factory = OutlookCOMBackend
    try:
        backend = backend_factory()
        hits = backend.recent(folder=ecfg.get("sync_folder", "Inbox"),
                              days=int(ecfg.get("sync_days", 3)), limit=50)
    except Exception as e:
        return {"status": "skipped", "error": str(e)[:200]}
    from .email.ingest import ingest_email
    new = seen = 0
    for h in hits:
        try:
            row = store.conn.execute(
                "SELECT 1 FROM evidence WHERE source_type='email_outlook'"
                " AND source_id=?", (h.entry_id,)).fetchone()
            if row:
                seen += 1
                continue
            full = backend.read(h.entry_id, max_chars=cfg.max_body_chars)
            ingest_email(store, full, note="email-sync",
                         auto=cfg.email_auto_promote)
            new += 1
        except Exception:
            seen += 1
    try:
        backend.close()
    except Exception:
        pass
    return {"status": "ok", "new": new, "seen": seen}


def _run_llm_pool(cfg, tasks: list) -> dict:
    """并发 LLM 提取：HTTP 在锁外并发，写库段持锁串行（SQLite 写安全）。"""
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from . import llm_extract
    from .db import connect
    from .ledger import MemoryStore
    conn = connect(cfg.db_path)
    init_db(conn)
    store = MemoryStore(conn, journal=backup.journaler(cfg))
    lock = threading.Lock()
    total = {"status": "ok", "tasks": len(tasks), "drafts": 0, "errors": 0,
             "samples": []}

    def work(t):
        source, key, text, project, scope, batch_id = t
        try:
            body = llm_extract.eligible(cfg, text, source)
            if not body:
                return 0
            h = llm_extract.state_hash(cfg, body)
            with lock:
                if conn.execute(
                        "SELECT 1 FROM llm_extract_state WHERE content_hash=?",
                        (h,)).fetchone():
                    return 0
            model_tag, out = llm_extract.call(cfg, body)     # 并发段：HTTP
            with lock:
                return llm_extract.ingest(                    # 串行段：写库
                    cfg, store, body=body, raw_out=out, model_tag=model_tag,
                    h=h, key=key, project=project, scope=scope, batch_id=batch_id)
        except Exception as e:
            with lock:
                total["errors"] += 1
                if len(total["samples"]) < 5:
                    total["samples"].append("llm %s: %s" % (key, str(e)[:200]))
            return 0

    workers = max(1, min(int((cfg.llm or {}).get("concurrency", 4)), 8))
    if tasks:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for n in pool.map(work, tasks):
                total["drafts"] += n
    conn.close()
    return total


def sync(cfg: Config = None, sources=None, full: bool = False) -> dict:
    cfg = cfg or Config.load()
    conn = connect(cfg.db_path)
    init_db(conn)
    store = MemoryStore(conn, journal=backup.journaler(cfg))
    sources = list(sources) if sources else list(cfg.sources)
    started = now_iso()
    batch_id = "sync-" + started.replace("-", "").replace(":", "")[:15]
    summary: dict = {"started_at": started, "sources": {}}

    llm_ok = False
    llm_tasks: list = []
    if (cfg.llm or {}).get("enabled"):
        try:
            from . import llm
            llm.resolve(cfg.llm)
            llm_ok = True
        except Exception as e:
            summary["llm"] = {"status": "disabled", "error": str(e)[:200]}

    for source in sources:
        root = cfg.sources.get(source)
        stat = {"files": 0, "parsed": 0, "skipped": 0, "errors": 0,
                "messages": 0, "candidates": 0, "inserted": 0,
                "llm_drafts": 0, "llm_errors": 0, "error_samples": []}
        if not root or not Path(root).exists():
            stat["status"] = "missing"
            summary["sources"][source] = stat
            continue
        for fp in discover_files(source, root):
            stat["files"] += 1
            key, size, mtime = file_fingerprint(source, fp)
            prev = conn.execute(
                "SELECT size, mtime, status FROM files WHERE path=?", (key,)).fetchone()
            if (prev and not full and prev["size"] == size
                    and prev["mtime"] == mtime and prev["status"] == "ok"):
                stat["skipped"] += 1
                continue
            try:
                parsed = parse_session(source, fp)
            except Exception as e:
                stat["errors"] += 1
                if len(stat["error_samples"]) < 5:
                    stat["error_samples"].append("%s: %s" % (fp, e))
                conn.execute(
                    "INSERT INTO files(path, source, size, mtime, parsed_at,"
                    " line_count, status, error) VALUES(?,?,?,?,?,?,?,?)"
                    " ON CONFLICT(path) DO UPDATE SET status='error',"
                    " error=excluded.error",
                    (key, source, size, mtime, now_iso(), 0, "error", str(e)[:300]))
                continue
            if parsed is None:
                conn.execute(
                    "INSERT INTO files(path, source, size, mtime, parsed_at,"
                    " line_count, status, error) VALUES(?,?,?,?,?,?,?,?)"
                    " ON CONFLICT(path) DO UPDATE SET status='skipped'",
                    (key, source, size, mtime, now_iso(), 0, "skipped", "unsupported"))
                continue
            sessions = parsed if isinstance(parsed, list) else [parsed]
            sessions = [s for s in sessions if s is not None]
            if not sessions:
                conn.execute(
                    "INSERT INTO files(path, source, size, mtime, parsed_at,"
                    " line_count, status, error) VALUES(?,?,?,?,?,?,?,?)"
                    " ON CONFLICT(path) DO UPDATE SET status='skipped'",
                    (key, source, size, mtime, now_iso(), 0, "skipped", "empty"))
                continue
            stat["parsed"] += 1
            n_msgs = 0
            for session in sessions:
                _process_session(store, conn, session, source, key, stat, cfg,
                                 batch_id, llm_ok, llm_tasks)
                n_msgs += len(session.messages)
            conn.execute(
                "INSERT INTO files(path, source, size, mtime, parsed_at,"
                " line_count, status, error) VALUES(?,?,?,?,?,?,?,?)"
                " ON CONFLICT(path) DO UPDATE SET size=excluded.size,"
                " mtime=excluded.mtime, parsed_at=excluded.parsed_at,"
                " line_count=excluded.line_count, status='ok', error=NULL",
                (key, source, size, mtime, now_iso(), n_msgs, "ok", None))
        conn.commit()
        summary["sources"][source] = stat

    # 并发 LLM 提取（HTTP 并发，写库串行；失败降级不影响规则管道）
    if llm_ok and llm_tasks:
        try:
            summary["llm"] = _run_llm_pool(cfg, llm_tasks)
        except Exception as e:
            summary["llm"] = {"status": "failed", "error": str(e)[:200]}
    conn.commit()

    # 邮件增量（失败不影响 sync 结果）
    try:
        summary["email"] = _sync_email(cfg, store)
    except Exception as e:
        summary["email"] = {"status": "skipped", "error": str(e)[:200]}

    from . import entity
    summary["entity"] = entity.rebuild_aliases(conn)
    summary["graph"] = graph.rebuild(conn)
    summary["counts"] = store.counts()
    if (cfg.backup or {}).get("daily", True):
        snap = backup.daily_hook(cfg)
        if snap:
            summary["backup"] = snap
    conn.execute("INSERT INTO sync_log(started_at, finished_at, summary)"
                 " VALUES(?,?,?)",
                 (started, now_iso(), json.dumps(summary, ensure_ascii=False)))
    conn.commit()
    conn.close()
    return summary


def watch(cfg: Config = None, interval_s: int = 300) -> None:
    """可选常驻模式：睡眠-唤醒循环。默认还是推荐外部调度（任务计划/harness）。"""
    cfg = cfg or Config.load()
    while True:
        try:
            s = sync(cfg)
            print(json.dumps({"ts": now_iso(), "counts": s.get("counts")},
                             ensure_ascii=False))
        except Exception as e:
            print("sync error:", e)
        time.sleep(max(30, int(interval_s)))


def _norm_value(v) -> str:
    return "".join(str(v).split())


def _near_dup(a, b) -> bool:
    sa, sb = _norm_value(a), _norm_value(b)
    if len(sa) < 12 or len(sb) < 12:
        return False
    return (sa in sb) or (sb in sa) or (sa[:20] == sb[:20])


def refresh_local_index(cfg: Config) -> dict:
    """Scheduled CLI sync refreshes the local index after final ledger changes."""
    from . import embed
    conn = connect(cfg.db_path)
    try:
        return embed.build(cfg, conn)
    finally:
        conn.close()


def digest(cfg: Config = None) -> dict:
    """消化：digest 前强制快照 -> 全部自动生效 -> 近似/归一去重 -> 矛盾挂起 -> 重建。

    社区实践（mem0 / Zep / letta）：记忆自动入库，错误靠事后撤回/纠正。
    矛盾只登记（conflict 表 + review conflicts 查看），不自动裁决旧事实。
    """
    cfg = cfg or Config.load()
    snap = ""
    try:
        snap = backup.snapshot(cfg, "pre-digest")
    except Exception:
        pass
    conn = connect(cfg.db_path)
    init_db(conn)
    store = MemoryStore(conn, journal=backup.journaler(cfg))
    now = now_iso()
    cur = conn.execute(
        "UPDATE memory SET status='active', valid_from=COALESCE(valid_from, ?),"
        " updated_at=? WHERE status='candidate'", (now, now))
    promoted = cur.rowcount
    conn.commit()

    merged = 0
    rows = [dict(r) for r in conn.execute(
        "SELECT memory_id, predicate, value, scope, recorded_at, status FROM memory"
        " WHERE status='active' ORDER BY recorded_at")]
    groups = {}
    for r in rows:
        groups.setdefault((r["predicate"], r["scope"]), []).append(r)
    for items in groups.values():
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                a, b = items[i], items[j]
                if a["status"] != "active" or b["status"] != "active":
                    continue
                if _near_dup(a["value"], b["value"]):
                    old, new = (a, b) if a["recorded_at"] <= b["recorded_at"] else (b, a)
                    if store.supersede(old["memory_id"], new["memory_id"],
                                       note="digest 近似去重"):
                        merged += 1
                        old["status"] = "superseded"

    # 归一去重：同谓词同 scope 下 norm_key 相同的变体（demo-proj ≡ DemoProj）
    from .entity import norm_key, rebuild_aliases
    merged_norm = 0
    actives = [dict(r) for r in conn.execute(
        "SELECT memory_id, predicate, value, scope, confidence, recorded_at"
        " FROM memory WHERE status='active' ORDER BY recorded_at")]
    ngroups = {}
    for r in actives:
        k = norm_key(r["value"])
        if len(k) >= 2:
            ngroups.setdefault((r["predicate"], r["scope"], k), []).append(r)
    for items in ngroups.values():
        if len(items) < 2:
            continue
        keep = sorted(items, key=lambda x: (-(x["confidence"] or 0),
                                            x["recorded_at"]))[0]
        for r in items:
            if r["memory_id"] != keep["memory_id"]:
                if store.supersede(r["memory_id"], keep["memory_id"],
                                   note="digest 归一去重"):
                    merged_norm += 1

    # 矛盾挂起：单值谓词（身份/决策）同 scope 出现不相似的不同值 -> 登记，不裁决
    conflicts_new = 0
    cgroups = {}
    for r in [x for x in actives if x["predicate"] in SINGLE_VALUE_PREDICATES]:
        cgroups.setdefault((r["predicate"], r["scope"]), []).append(r)
    for items in cgroups.values():
        pairs = 0
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                if pairs >= MAX_CONFLICT_PAIRS_PER_GROUP:
                    break
                a, b = items[i], items[j]
                if _near_dup(a["value"], b["value"]) or (
                        norm_key(a["value"]) == norm_key(b["value"])):
                    continue
                pair = sorted([a["memory_id"], b["memory_id"]])
                cc = conn.execute(
                    "INSERT OR IGNORE INTO conflict(memory_id_a, memory_id_b,"
                    " predicate, scope, detected_at) VALUES(?,?,?,?,?)",
                    (pair[0], pair[1], a["predicate"], a["scope"], now))
                conflicts_new += cc.rowcount

    alias_stats = rebuild_aliases(conn)
    stats = graph.rebuild(conn)
    out = {"promoted": promoted, "merged_near_duplicates": merged,
           "merged_norm_variants": merged_norm, "conflicts_new": conflicts_new,
           "snapshot": snap, "entity": alias_stats,
           "counts": store.counts(), "graph": stats,
           "policy": "auto（社区实践）；纠正用 aimem review decide --action retract；"
                     "矛盾看 aimem review conflicts（只登记不裁决）"}
    conn.execute("INSERT INTO sync_log(started_at, finished_at, summary)"
                 " VALUES(?,?,?)",
                 (now, now_iso(), json.dumps(out, ensure_ascii=False)))
    conn.commit()
    conn.close()
    return out


TRIAGE_PROMPT = (
    "你是记忆系统的矛盾初筛器。下面是同一谓词(身份)下的两条陈述。\n"
    "只判断它们是否属于同一事实维度(如:都是姓名/都是雇主/都是职位/都是地点)，"
    "不判断事实真假。\n"
    '输出JSON: {"same_dimension": true/false, "dimension_a": "...", '
    '"dimension_b": "...", "verdict": "coexist|contradict|unclear"}\n'
    "规则: 不同维度 -> coexist；同维度且值明显互斥 -> contradict；拿不准 -> unclear。\n\n"
    "陈述A: %s\n陈述B: %s"
)


def triage_conflicts(cfg, conn, *, limit: int = 50) -> dict:
    """LLM 辅助矛盾初筛（flash 即可）：把『不同维度=可共存』的噪音对标记解决；
    真矛盾/不确定仍留人工。LLM 无裁决权——不撤回、不改写任何事实。"""
    from .llm import chat, parse_json_block
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM conflict WHERE resolved=0 ORDER BY detected_at LIMIT ?",
        (limit,))]
    resolved, kept, errors = [], [], 0
    for c in rows:
        a = conn.execute("SELECT predicate, value FROM memory WHERE memory_id=?",
                         (c["memory_id_a"],)).fetchone()
        b = conn.execute("SELECT predicate, value FROM memory WHERE memory_id=?",
                         (c["memory_id_b"],)).fetchone()
        if not a or not b:
            conn.execute(
                "UPDATE conflict SET resolved=1 WHERE memory_id_a=? AND memory_id_b=?",
                (c["memory_id_a"], c["memory_id_b"]))
            continue
        try:
            raw = chat(cfg.llm, [{"role": "user",
                                  "content": TRIAGE_PROMPT % (a["value"], b["value"])}],
                       max_tokens=300)
            v = parse_json_block(raw) or {}
            verdict = str(v.get("verdict", "unclear")).lower()
        except Exception:
            errors += 1
            continue
        item = {"pair": [c["memory_id_a"][:10], c["memory_id_b"][:10]],
                "verdict": verdict,
                "dimensions": [v.get("dimension_a"), v.get("dimension_b")],
                "values": [a["value"], b["value"]]}
        if verdict == "coexist":
            conn.execute(
                "UPDATE conflict SET resolved=1 WHERE memory_id_a=? AND memory_id_b=?",
                (c["memory_id_a"], c["memory_id_b"]))
            resolved.append(item)
        else:
            kept.append(item)
    conn.commit()
    return {"triaged": len(rows), "auto_resolved": len(resolved),
            "kept_pending": kept, "errors": errors}

