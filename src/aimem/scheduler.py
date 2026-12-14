"""同步：幂等、可重复调用（设计给 harness / 任务计划程序随便谁调）。

- 按文件 size+mtime 跳过未变文件（追加中的会话会重解析，确定性 ID 保证不重复）；
- 规则提取前置；LLM 补充提取可选（content_hash 防重、失败只记录不炸 sync）；
- 收尾：邮件增量（可选）、每日备份（可选）、实体归一 + 重建派生图谱；
- digest：批量变更前强制快照 + 全自动生效 + 近似/归一去重 + 矛盾挂起（只登记不裁决）。
"""
from __future__ import annotations

import json
import time
from dataclasses import replace
from pathlib import Path

from . import backup, decisions, graph, msg_cursor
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
# 模型自报置信度达到这条线的事实，由 sync 收尾直接晋级；digest 复用同一常量。
LLM_AUTO_PROMOTE = 0.9


def decision_projects(cfg):
    settings = cfg.decisions if isinstance(cfg.decisions, dict) else {}
    projects = settings.get("projects")
    return {k: v for k, v in projects.items() if isinstance(v, dict)} if isinstance(projects, dict) else {}


def _explicit_members(settings, key):
    items = settings.get(key)
    return {x for x in items if isinstance(x, str) and x} if isinstance(items, list) else set()


def _decision_from_session(cfg, session, source, message, evidence_id):
    if source != "dsh" or not session.project:
        return None
    projects = [p for p, settings in decision_projects(cfg).items()
                if session.project in _explicit_members(settings, "dsh_cwd")]
    if len(projects) == 1:
        return decisions.parse_evidence(message.text, evidence_id=evidence_id,
                                        ts=message.ts, project=projects[0])
    return None


def _decision_from_email(cfg, mail, folder, evidence_id):
    if not mail.directory_sender or mail.body_truncated:
        return None
    projects = [p for p, settings in decision_projects(cfg).items()
                if folder in _explicit_members(settings, "outlook_folders")
                and mail.directory_sender.casefold() in
                {x.casefold() for x in _explicit_members(settings, "exchange_senders")}]
    if len(projects) == 1:
        return decisions.parse_evidence(mail.body, evidence_id=evidence_id,
                                        ts=str(mail.received), project=projects[0],
                                        authoritative=True)
    return None


def _record_decisions(conn, events, summary):
    if events:
        delta = decisions.ingest(conn, events)
        for key in ("inserted", "blocked", "unchanged", "affected_issues"):
            summary[key] += delta[key]


def _process_session(store, conn, session, source, key, stat, cfg, batch_id,
                      llm_ok, llm_tasks=None, skip: int = 0):
    # 工具统计是 (path, tool) 的绝对值，始终按整份会话算，避免增量时被截断。
    from . import retained
    original = session
    tools = session.tool_counts
    if skip > 0:
        # 只处理游标之后的新消息：证据/候选/决策都不重复产生。
        session = replace(session, messages=session.messages[skip:])
    stat["messages"] += len(session.messages)
    if source in DOC_SOURCES:
        if not session.project:
            session.project = key
        if not session.scope or session.scope == "global":
            session.scope = scope_from_path(key)
    session = replace(session, messages=[
        m for m in session.messages if not (m.is_human and retained.blocked(conn,source,content_hash(m.text)))])
    events = []
    for m in session.human_messages:
        eid = store.add_evidence(kind="session_message", source_type=source,
                                 source_id=key, locator=m.locator, speaker="user",
                                 ts=m.ts, excerpt=m.text,
                                 content_hash=content_hash(m.text))
        event = _decision_from_session(cfg, session, source, m, eid)
        if event is not None:
            events.append(event)
    if source in AI_LOG_SOURCES - DOC_SOURCES and source in cfg.sources:
        retained.archive(conn, original, source, key)
    _record_decisions(conn, events, stat["decisions"])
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
    for tool, n in tools.items():
        conn.execute(
            "INSERT INTO tool_use_stat(path, project, tool, source, uses)"
            " VALUES(?,?,?,?,?)"
            " ON CONFLICT(path, tool) DO UPDATE SET uses=excluded.uses",
            (key, session.scope or "global", tool, source, int(n)))
    # LLM 补充提取：只收集任务，sync 尾部线程池并发跑（HTTP 并发 + 写库串行）
    messages = session.human_messages
    if "summary_since" in (cfg.llm or {}):
        from .summary_scope import observe, recent
        from .extraction_policy import allows
        messages = [m for m in messages if observe(conn, source, m)
                    and recent(m, cfg.llm["summary_since"])]
        llm_ok = llm_ok and allows(cfg, source)
    if llm_ok and messages and llm_tasks is not None:
        from .summary_scope import batches
        limit = int(cfg.llm.get("max_batch_chars") or 6000) if "summary_since" in cfg.llm else float("inf")
        for text in batches((m.text for m in messages), limit):
            llm_tasks.append((source, key, text, session.project,
                              session.scope or "global", batch_id))


def _sync_email(cfg, store, backend_factory=None) -> dict:
    """Run each selected folder independently without exposing paths in receipts."""
    ecfg = cfg.email or {}
    if not ecfg.get("sync_enabled", True):
        return {"status": "disabled"}
    if "scoped_folders" not in ecfg:
        return _sync_email_folder(cfg, store, backend_factory, ecfg.get("sync_folder", "Inbox"))
    from .email.scope import exact_folder_path
    selected = ecfg["scoped_folders"]
    if not isinstance(selected, (list, tuple)) or not 0 < len(selected) <= 20 or not all(map(exact_folder_path, selected)):
        return {"status": "failed", "error_type": "InvalidFolderSelection"}
    folders = tuple(dict.fromkeys(selected))
    if ("history" in ecfg or "folder_plans" in ecfg or "plugin_outlook_recent_days" in ecfg
            or ("plugin_outlook_history_from" in ecfg and "plugin_outlook_identities" in ecfg)):
        return _sync_email_backfill(cfg, store, backend_factory, folders)
    counters = ("new", "seen", "errors", "skipped_non_mail", "batches_completed", "folders_pending",
                "recheck_batches_completed", "recheck_folders_pending", "recheck_errors", "dense_windows",
                "folders_identity_changed", "folders_binding_invalid")
    total = dict.fromkeys(counters, 0)
    total.update(folders=len(folders), folders_failed=0, decisions=_decision_counts())
    failed = 0
    for folder in folders:
        part = _sync_email_folder(cfg, store, backend_factory, folder, scoped=True)
        total["folders_failed"] += int(part["status"] == "failed" or bool(part["errors"]))
        failed += int(part["status"] == "failed")
        for key in counters:
            total[key] += part.get(key, 0)
        for key in total["decisions"]:
            total["decisions"][key] += part["decisions"][key]
    pending = total["folders_failed"] or total["folders_pending"] or total["recheck_folders_pending"]
    total["status"] = "failed" if failed == len(folders) else "partial" if pending else "ok"
    return total


def _sync_email_backfill(cfg, store, backend_factory, folders):
    """按预算批次回填历史：一个批次覆盖多个窗口，缺口优先。"""
    from datetime import datetime, timezone

    from .email import backfill
    from .email.plan_spec import InvalidHistoryPlan, resolve_all

    ecfg = cfg.email or {}
    now = ecfg.get("_cutoff") or datetime.now(timezone.utc).replace(second=0, microsecond=0)
    try:
        plans = resolve_all(ecfg, folders, now=now,
                            legacy_days_default=int(ecfg.get('sync_days', 3)))
    except InvalidHistoryPlan as exc:
        # 配置自相矛盾时整体失败，绝不猜默认值静默降级。
        return {'status': 'failed', 'error_type': 'InvalidHistoryPlan',
                'error_detail': str(exc), 'errors': 1, 'folders': len(folders)}

    budget = backfill.budget_settings(ecfg)
    if backend_factory is None:
        from .email.outlook_com import OutlookCOMBackend
        backend_factory = OutlookCOMBackend

    backend = None
    identities, identity_errors, invalid = {}, 0, 0
    try:
        backend = backend_factory()
        from .email.scope import valid_folder_identity
        bound = ecfg.get('plugin_outlook_identities')
        for plan in plans:
            expected = bound.get(plan.folder) if isinstance(bound, dict) else None
            try:
                if 'plugin_outlook_identities' in ecfg and not valid_folder_identity(expected):
                    invalid += 1
                    identity_errors += 1
                    continue
                identity = (tuple(expected) if expected
                            else backend.folder_identity(plan.folder))
                if not valid_folder_identity(identity) or backend.folder_identity(plan.folder) != tuple(identity):
                    raise RuntimeError('authorized folder identity changed')
                identities[plan.folder] = tuple(identity)
            except Exception:
                identity_errors += 1

        if identity_errors and "_cutoff" in ecfg:
            return {"status": "failed", "folders_failed": identity_errors, "errors": identity_errors}
        usable = [p for p in plans if p.folder in identities]
        outcome = backfill.plan_windows(store.conn, usable, identities, now=now,
                                        budget=budget)
        store.conn.commit()

        def scan(folder, identity, window):
            return window, backend.scan_window(folder, window, expected_identity=identity, limit=1000)

        decisions = _decision_counts()

        def ingest(folder, identity, window, hits, counters):
            counters.update(skipped_non_mail=0, decisions=decisions)
            _ingest_mail_hits(cfg, store, backend, folder, hits, counters,
                              scoped=True, window=window, identity=identity)

        stats = backfill.run_batch(store.conn, outcome, backend, identities,
                                   scan=scan, ingest=ingest, now=now,
                                   budget=budget, stop=ecfg.get("_stop"))
    except Exception as exc:
        store.conn.rollback()
        return {'status': 'failed', 'error_type': type(exc).__name__,
                'errors': 1, 'folders': len(folders)}
    finally:
        if backend is not None:
            try:
                backend.close()
            except Exception:
                pass

    from .email.migrate import pending_gaps
    remaining = {}
    for index, plan in enumerate(usable):
        key = backfill._scope_key(plan, identities[plan.folder])
        ceiling = min(plan.ceiling, now)
        todo = max(0, (ceiling - backfill._covered_to(store.conn, key)).total_seconds())
        todo += sum(max(0, (min(end, ceiling)-start).total_seconds())
                    for start, end in pending_gaps(store.conn, key))
        if todo:
            remaining[str(index + 1)] = round(todo / 86400, 4)
    result = {
        'status': 'ok',
        'folders': len(folders),
        'folders_failed': identity_errors,
        'folders_identity_changed': identity_errors - invalid,
        'folders_binding_invalid': invalid,
        # new/seen 用"实际落库量"：ingest 逐封提交，窗口后判失败也不会回滚这些邮件。
        'new': stats.get('ingested_new', stats['new']),
        'seen': stats.get('ingested_seen', stats['seen']),
        'errors': stats['errors'] + identity_errors,
        'excluded': stats.get('excluded', 0),
        'ingest_errors': stats.get('ingest_errors', 0),
        'skipped_non_mail': stats['skipped_non_mail'],
        'dense_windows': stats.get('dense', 0),
        'windows_total': stats['windows_total'],
        'windows_done': stats['windows_done'],
        'windows_failed': stats['windows_failed'],
        'deferred': stats['deferred'],
        'wall_ms': stats['wall_ms'],
        'batches_completed': stats['windows_done'],
        'folders_pending': len(remaining),
        'recheck_batches_completed': stats['rechecks'],
        'caught_up': len(usable) - len(remaining),
        'remaining_days': remaining,
        'decisions': decisions,
    }
    if stats.get('aborted'):
        result['aborted'] = stats['aborted']
    if stats.get('failures'):
        # 失败必须能自解释，否则增量卡住时无从排查。
        result['failures'] = stats['failures']
    if result['errors'] or result['folders_pending'] or stats['deferred'] or stats['windows_failed']:
        result['status'] = 'partial'
    if not usable or (not result['windows_done'] and result['errors']):
        result['status'] = 'failed'
    return result


def _sync_email_folder(cfg, store, backend_factory, folder, *, scoped=False, now=None):
    from datetime import datetime, timezone
    from .email.backend import FolderIdentityChanged

    ecfg = cfg.email or {}
    if backend_factory is None:
        from .email.outlook_com import OutlookCOMBackend
        backend_factory = OutlookCOMBackend
    backend = None
    result = {"status": "ok", "new": 0, "seen": 0, "errors": 0, "skipped_non_mail": 0,
              "decisions": _decision_counts()}
    try:
        identity = None
        bindings = ecfg.get("plugin_outlook_identities") if scoped else None
        if scoped and "plugin_outlook_identities" in ecfg:
            from .email.scope import valid_folder_identity

            bound = bindings.get(folder) if isinstance(bindings, dict) else None
            if not valid_folder_identity(bound):
                return {**result, "status": "failed", "errors": 1, "folders_binding_invalid": 1}
            identity = tuple(bound)
        backend = backend_factory()
        if identity is not None and backend.folder_identity(folder) != identity:
            raise FolderIdentityChanged("Authorized Outlook folder identity changed")
        if scoped and "plugin_outlook_history_from" in ecfg:
            from .email.progress import advance, advance_recheck, plan, plan_recheck

            now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(second=0, microsecond=0)
            floor = datetime.fromisoformat(ecfg["plugin_outlook_history_from"])
            if identity is None:
                identity = backend.folder_identity(folder)
            progress_key, forward = plan(store.conn, folder=folder, store_id=identity[0], folder_id=identity[1],
                                         history_from=floor, now=now)
            # Freeze the sweep against the checkpoint from before this run.
            recheck, stop = plan_recheck(store.conn, progress_key, history_from=floor, now=now)
            store.conn.commit()
            for kind, window in (("forward", forward), ("recheck", recheck)):
                if window is None:
                    continue
                pending = "folders_pending" if kind == "forward" else "recheck_folders_pending"
                completed = "batches_completed" if kind == "forward" else "recheck_batches_completed"
                result[pending] = 1
                previous_errors = result["errors"]
                try:
                    window, scan = _scan_email_window(backend, folder, identity, window)
                    result["errors"] += scan.errors
                    result["skipped_non_mail"] += scan.skipped_non_mail
                    _ingest_mail_hits(cfg, store, backend, folder, scan.hits, result,
                                      scoped=True, window=window, identity=identity)
                    if result["errors"] == previous_errors:
                        advanced = (advance(store.conn, progress_key, window, complete=True) if kind == "forward"
                                    else advance_recheck(store.conn, progress_key, window, stop=stop, now=now))
                        if not advanced:
                            raise RuntimeError("Outlook checkpoint changed")
                        store.conn.commit()
                        result[completed] = 1
                        result[pending] = int(window.end < (now if kind == "forward" else stop))
                except FolderIdentityChanged:
                    raise
                except Exception as exc:
                    store.conn.rollback()
                    result["errors"] += 1
                    if isinstance(exc, _DenseOutlookWindow):
                        result["dense_windows"] = result.get("dense_windows", 0) + 1
                if kind == "recheck":
                    result["recheck_errors"] = result["errors"] - previous_errors
        else:
            scan_args = {"folder": folder, "limit": 50, "days": int(ecfg.get("sync_days", 3))}
            if scoped or hasattr(backend, "recent_with_report"):
                if scoped:
                    scan_args["strict_window"] = True
                if identity is not None:
                    scan_args["expected_identity"] = identity
                scan = backend.recent_with_report(**scan_args)
                hits = scan.hits
                result["skipped_non_mail"] = scan.skipped_non_mail
                result["errors"] = scan.errors
            else:
                hits = backend.recent(**scan_args)
            _ingest_mail_hits(cfg, store, backend, folder, hits, result, scoped=scoped, identity=identity)
    except FolderIdentityChanged:
        store.conn.rollback()
        return {**result, "status": "failed", "errors": result["errors"] + 1, "folders_identity_changed": 1}
    except Exception as exc:
        store.conn.rollback()
        return {**result, "status": "failed", "errors": result["errors"] + 1,
                "error_type": type(exc).__name__}
    finally:
        if backend is not None:
            try:
                backend.close()
            except Exception:
                pass
    if result["errors"] or result.get("folders_pending") or result.get("recheck_folders_pending"):
        result["status"] = "partial"
    return result


class _DenseOutlookWindow(ValueError):
    pass


def _scan_email_window(backend, folder, identity, window):
    from datetime import timedelta
    from .email.progress import Window

    while True:
        scan = backend.scan_window(folder, window, expected_identity=identity)
        if not scan.truncated:
            return window, scan
        minutes = (window.end - window.start) // timedelta(minutes=1)
        if minutes <= 1:
            raise _DenseOutlookWindow("Outlook batch too dense to advance safely")
        window = Window(window.start, window.start + timedelta(minutes=minutes // 2))


def _ingest_mail_hits(cfg, store, backend, folder, hits, result, *, scoped, window=None, identity=None):
    from .email.backend import FolderIdentityChanged, NotMailItem
    from .email.ingest import ingest_email, is_email_indexed
    ecfg = cfg.email or {}
    for h in hits:
        try:
            if is_email_indexed(store, h.entry_id):
                result["seen"] += 1
                continue
            try:
                if window is not None or identity is not None:
                    full = backend.read_in_folder(h.entry_id, folder, max_chars=cfg.max_body_chars,
                                                  expected_identity=identity, window=window)
                elif scoped or ecfg.get("require_scoped_read") is True:
                    full = backend.read_in_folder(h.entry_id, folder, max_chars=cfg.max_body_chars)
                else:
                    full = backend.read(h.entry_id, max_chars=cfg.max_body_chars)
            except NotMailItem:
                result["skipped_non_mail"] += 1
                continue
            if scoped and "memory_scope" in ecfg:
                from .email.onboarding import excluded
                if excluded(full, ecfg["memory_scope"]):
                    result["excluded"] = result.get("excluded", 0) + 1
                    continue
            change = _decision_counts()
            def project_mail(eid):
                event = _decision_from_email(cfg, full, folder, eid)
                if event is not None:
                    _record_decisions(store.conn, [event], change)
            ingest_email(store, full, note="email-sync", auto=cfg.email_auto_promote,
                         before_commit=project_mail)
            store.conn.commit()
            for key, value in change.items():
                result["decisions"][key] += value
            result["new"] += 1
        except FolderIdentityChanged:
            raise
        except Exception:
            store.conn.rollback()
            result["errors"] += 1


def _run_llm_pool(cfg, tasks: list) -> dict:
    """并发模型提取：调用在锁外并发，写库段持锁串行（SQLite 写安全）。

    每个任务两条线：用户中心事实（llm_extract）与实体/关系（kg_extract）。
    模型由配置的 pin 或 DSH 当前选择决定，这里没有任何 per-call 覆盖。
    kg 失败只记账，不影响事实提取与规则管道。
    """
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from . import kg_extract, llm_extract
    from .model_privacy import extraction_view
    from .db import connect
    from .ledger import MemoryStore
    conn = connect(cfg.db_path)
    init_db(conn)
    store = MemoryStore(conn, journal=backup.journaler(cfg))
    lock = threading.Lock()
    total = {"status": "ok", "tasks": len(tasks), "drafts": 0, "errors": 0,
             "kg_entities": 0, "kg_relations": 0, "kg_errors": 0, "samples": []}

    def _note_kg_error(key, exc):
        with lock:
            total["kg_errors"] += 1
            if len(total["samples"]) < 5:
                total["samples"].append("kg: " + type(exc).__name__)

    def work(t):
        source, key, text, project, scope, batch_id = t
        drafts = 0
        view = None
        try:
            body = llm_extract.eligible(cfg, text, source)
            if body:
                h = llm_extract.state_hash(cfg, body)
                with lock:
                    cached = conn.execute(
                        "SELECT 1 FROM llm_extract_state WHERE content_hash=?",
                        (h,)).fetchone()
                if not cached:
                    view = extraction_view(cfg, text)
                    model_tag, out = llm_extract.call(cfg, view)  # 模型调用
                    with lock:
                        drafts = llm_extract.ingest(                     # 写库
                            cfg, store, body=view, raw_out=out, model_tag=model_tag,
                            h=h, key=key, project=project, scope=scope,
                            batch_id=batch_id)
            try:
                kg_body = kg_extract.eligible(cfg, text, source)
                if kg_body:
                    kh = kg_extract.state_hash(cfg, kg_body)
                    with lock:
                        kg_cached = conn.execute(
                            "SELECT 1 FROM kg_extract_state WHERE content_hash=?",
                            (kh,)).fetchone()
                    if not kg_cached:
                        if view is None:
                            view = extraction_view(cfg, text)
                        kg_tag, kg_out = kg_extract.call(cfg, view)
                        with lock:
                            got = kg_extract.ingest(cfg, store, body=view,
                                                    raw_out=kg_out,
                                                    model_tag=kg_tag, h=kh, key=key)
                        with lock:
                            total["kg_entities"] += got["entities"]
                            total["kg_relations"] += got["relations"]
            except Exception as e:
                # 实体/关系抽不出来就退回规则关系，别让事实提取跟着失败。
                _note_kg_error(key, e)
        except Exception as e:
            with lock:
                total["errors"] += 1
                if len(total["samples"]) < 5:
                    total["samples"].append("llm: " + type(e).__name__)
        return drafts

    workers = max(1, min(int((cfg.llm or {}).get("concurrency", 4)), 8))
    if tasks:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for n in pool.map(work, tasks):
                total["drafts"] += n
    conn.close()
    return total


def _decision_counts():
    return dict.fromkeys(("inserted", "blocked", "unchanged", "affected_issues"), 0)


def promote_llm_candidates(conn, cfg=None, *, now: str | None = None) -> int:
    """把高置信的模型候选晋级为 active；每次 sync 都跑，幂等且可补历史。

    插件路径从不调用 digest()，没有这一步，llm:* 候选会永远不可召回。
    只动 llm:% 且 >= LLM_AUTO_PROMOTE 的候选，不碰规则/邮件/文档候选。
    """
    if cfg and isinstance(cfg.quality, dict) and cfg.quality.get("enabled") is True:
        from .promote_policy import decide
        return decide(conn, cfg, now=now)["promote"]
    now = now or now_iso()
    cur = conn.execute(
        "UPDATE memory SET status='active', valid_from=COALESCE(valid_from, ?),"
        " updated_at=? WHERE status='candidate' AND source_type LIKE 'llm:%'"
        " AND decay_at IS NULL AND instr(value, '<REDACTED:') = 0"
        " AND COALESCE(confidence, 0) >= ?",
        (now, now, LLM_AUTO_PROMOTE))
    conn.commit()
    return cur.rowcount


def sync(cfg: Config = None, sources=None, full: bool = False, *, history=()) -> dict:
    cfg = cfg or Config.load()
    conn = connect(cfg.db_path)
    init_db(conn)
    store = MemoryStore(conn, journal=backup.journaler(cfg))
    decisions.init(conn)
    sources = list(sources) if sources is not None else list(cfg.sources)
    started = now_iso()
    batch_id = "sync-" + started.replace("-", "").replace(":", "")[:15]
    summary: dict = {"started_at": started, "sources": {}}

    llm_ok = False
    llm_tasks: list = []
    incremental = (cfg.llm or {}).get("summary_incremental", True) is True
    if (cfg.llm or {}).get("enabled") and (history or incremental):
        try:
            from . import llm
            llm.resolve(cfg.llm)
            llm_tasks.extend((*t, batch_id) for t in history)
            llm_ok = incremental
        except Exception as e:
            summary["llm"] = {"status": "disabled", "error": str(e)[:200]}

    for source in sources:
        root = cfg.sources.get(source)
        stat = {"files": 0, "parsed": 0, "skipped": 0, "errors": 0,
                "messages": 0, "candidates": 0, "inserted": 0,
                "llm_drafts": 0, "llm_errors": 0, "error_samples": [],
                "status": "ok", "decisions": _decision_counts()}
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
            file_error = None
            try:
                # 消息级游标：只处理上次之后新增的消息；文件被改写则前缀失配，
                # 整份重解析（游标只是省重复工作，不是第二事实源）。
                # full=True 是真回放：忽略游标，整份重跑（游标随后重写）。
                plan = ({"skip": {}} if full
                        else msg_cursor.plan(conn, key, sessions))
                for index, session in enumerate(sessions):
                    _process_session(store, conn, session, source, key, stat, cfg,
                                     batch_id, llm_ok, llm_tasks,
                                     skip=plan["skip"].get(index, 0))
                    n_msgs += len(session.messages)
            except Exception as e:
                file_error = "%s: %s" % (type(e).__name__, str(e)[:200])
                stat["errors"] += 1
                if len(stat["error_samples"]) < 5:
                    stat["error_samples"].append("%s: %s" % (fp, file_error))
                # 失败不推进游标：下次整份重解析，不跳过没落库的消息。
                msg_cursor.clear(conn, key)
            else:
                msg_cursor.advance(conn, key, sessions)
            conn.execute(
                "INSERT INTO files(path, source, size, mtime, parsed_at,"
                " line_count, status, error) VALUES(?,?,?,?,?,?,?,?)"
                " ON CONFLICT(path) DO UPDATE SET size=excluded.size,"
                " mtime=excluded.mtime, parsed_at=excluded.parsed_at,"
                " line_count=excluded.line_count, status=excluded.status,"
                " error=excluded.error",
                (key, source, size, mtime, now_iso(), n_msgs,
                 "error" if file_error else "ok", file_error))
        conn.commit()
        summary["sources"][source] = stat

    # 并发 LLM 提取（HTTP 并发，写库串行；失败降级不影响规则管道）
    if llm_tasks:
        try:
            summary["llm"] = _run_llm_pool(cfg, llm_tasks)
        except Exception as e:
            summary["llm"] = {"status": "failed", "error": str(e)[:200]}
    conn.commit()

    # 模型事实写入时是 candidate；DSH 插件不跑 digest()，所以在每次 sync
    # 收尾补一次幂等晋级（也补上升级前卡住的候选）。
    summary["promoted"] = promote_llm_candidates(conn, cfg)

    # 邮件增量（失败不影响 sync 结果）
    try:
        summary["email"] = _sync_email(cfg, store)
    except Exception as e:
        summary["email"] = {"status": "failed", "error_type": type(e).__name__}

    from . import entity, preferences, relation_projection
    summary["entity"] = entity.rebuild_aliases(conn)
    try:
        summary["preferences"] = preferences.write(cfg, conn)
    except Exception as exc:
        summary["preferences"] = {"status": "failed",
                                  "error_type": type(exc).__name__}
    try:
        summary["dreaming"] = relation_projection.refresh(conn, business_relations=cfg.graph_business_relations)
        summary["graph"] = graph.rebuild(conn, relations=relation_projection.iter_current(
            conn, business_relations=cfg.graph_business_relations))
    except Exception as exc:
        summary["dreaming"] = {**summary.get("dreaming", {}), "status": "failed",
                              "error_type": type(exc).__name__}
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
    from .sync_lock import sync_lock
    cfg = cfg or Config.load()
    while True:
        try:
            with sync_lock(cfg.db_path):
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
    """消化：digest 前强制快照 -> 非模型候选自动生效 -> 近似/归一去重 -> 矛盾挂起 -> 重建。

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
    model_count = promote_llm_candidates(conn, cfg)
    now = now_iso()
    cur = conn.execute(
        "UPDATE memory SET status='active', valid_from=COALESCE(valid_from, ?),"
        " updated_at=? WHERE status='candidate'"
        " AND source_type NOT LIKE 'llm:%'",
        (now, now))
    promoted = cur.rowcount + model_count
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
    stats = graph.rebuild(conn, business_relations=cfg.graph_business_relations)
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

