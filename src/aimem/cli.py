"""aimem 命令行：init / sync / digest / status / search / review / graph /
serve / doctor / backup / restore / index / entity / retention。"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone

from . import __version__
from .config import Config
from .mcp_server import _ensure_utf8


def _j(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)


def main(argv=None) -> int:
    _ensure_utf8()
    ap = argparse.ArgumentParser(
        prog="aimem",
        description="aimem：AI 个人记忆台账（SQLite 唯一权威源 + 只读 MCP + LLM 提取）")
    ap.add_argument("--version", action="store_true", help="显示版本")
    sub = ap.add_subparsers(dest="cmd")

    sub.add_parser("init", help="初始化 ~/.aimem（配置 + 空库）")

    p = sub.add_parser("sync", help="增量同步数据源（幂等，可由 harness/任务计划反复调用）")
    p.add_argument("--source", action="append", dest="sources",
                   help="限定数据源（可重复）")
    p.add_argument("--full", action="store_true", help="忽略文件指纹强制重扫（LLM 回填也走这个）")
    p.add_argument("--digest", action="store_true",
                   help="同步后立即 digest（晋级/去重/矛盾检测；计划任务用这个闭环）")

    p = sub.add_parser("digest", help="消化待审：快照->全自动生效->去重->矛盾挂起->重建图谱")
    p = sub.add_parser("status", help="台账状态")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("evidence", help="本地查询带出处的会话或邮件证据")
    p.add_argument("query")
    p.add_argument("--source-type", default=None, help="显式传 email_outlook 才检索邮件")
    p.add_argument("--source-id", default=None)
    p.add_argument("--limit", type=int, default=10)

    p = sub.add_parser("decision", help="本地查项目决策、撤销证据（不发送给模型）")
    decision = p.add_subparsers(dest="decision_action", required=True)
    d = decision.add_parser("show")
    d.add_argument("project")
    d.add_argument("issue")
    d = decision.add_parser("retract-evidence")
    d.add_argument("evidence_id")

    p = sub.add_parser("search", help="检索记忆（FTS + 可选向量/查询扩展融合）")
    p.add_argument("query")
    p.add_argument("--scope", default=None)
    p.add_argument("--as-of", dest="as_of", default=None)
    p.add_argument("--status", dest="status", default="active",
                   help="active/candidate/any")
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--json", action="store_true")

    rp = sub.add_parser("review", help="人审：待选/矛盾/批次（生效/拒绝/撤回）")
    rsub = rp.add_subparsers(dest="rop")
    p = rsub.add_parser("list")
    p.add_argument("--status", default="candidate")
    p.add_argument("--limit", type=int, default=30)
    p.add_argument("--json", action="store_true")
    p = rsub.add_parser("show")
    p.add_argument("memory_id")
    p = rsub.add_parser("decide")
    p.add_argument("--id", required=True)
    p.add_argument("--action", required=True,
                   choices=["promote", "reject", "retract"])
    p.add_argument("--note", default=None)
    p = rsub.add_parser("approve")
    p.add_argument("--min-confidence", type=float, default=0.85)
    p.add_argument("--source", default=None)
    p = rsub.add_parser("conflicts", help="查看矛盾挂起（只登记不裁决）")
    p.add_argument("--limit", type=int, default=30)
    p.add_argument("--resolve", nargs=2, metavar=("ID_A", "ID_B"),
                   help="标记一对矛盾已解决（错误方请另行 retract）")
    p.add_argument("--triage", action="store_true",
                   help="LLM 辅助初筛：自动解决不同维度的共存对（不撤回任何事实）")
    p = rsub.add_parser("batch", help="按 batch_id 整批撤回（提取器出错时纠错）")
    p.add_argument("--id", required=True, help="batch_id（见 memory.batch_id）")
    p.add_argument("--action", default="retract", choices=["retract"])

    p = sub.add_parser("graph", help="图谱查询 / 重建 / 导出")
    p.add_argument("--node", default=None)
    p.add_argument("--rel", default=None)
    p.add_argument("--depth", type=int, default=1)
    p.add_argument("--evidence-only", action="store_true")
    p.add_argument("--through-user", action="store_true", help="允许把 user 作为中间节点")
    p.add_argument("--history", action="store_true", help="同时显示已被替代的台账边")
    p.add_argument("--rebuild", action="store_true")
    p.add_argument("--export", default=None, help="导出文件路径")
    p.add_argument("--format", dest="fmt", default="gv", choices=["gv", "drawio"])
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("entity", help="实体归一：别名统计/重建/人工合并")
    p.add_argument("--rebuild", action="store_true")
    p.add_argument("--merge", nargs=2, metavar=("ALIAS", "CANONICAL"),
                   help="人工合并两个实体名（旧台账别名）")
    aliases = p.add_mutually_exclusive_group()
    aliases.add_argument("--alias", nargs=3, metavar=("KIND", "ALIAS", "CANONICAL"))
    aliases.add_argument("--unalias", nargs=2, metavar=("KIND", "ALIAS"))

    p = sub.add_parser("backup", help="立即快照（VACUUM INTO，带 quick_check）")
    p.add_argument("--reason", default="manual")
    p = sub.add_parser("restore", help="恢复快照并重放库外事件日志（撤回不复活）")
    p.add_argument("path")
    p.add_argument("--no-replay", dest="no_replay", action="store_true",
                   help="不重放 events.jsonl（一般不要用）")

    p = sub.add_parser("index", help="为 active 记忆建向量索引（端点不支持则降级）")
    p = sub.add_parser("retention", help="证据保留策略（默认 dry-run；台账记忆永不删）")
    p.add_argument("--days", type=int, default=None)
    p.add_argument("--apply", action="store_true")

    p = sub.add_parser("watch", help="常驻模式：睡眠-唤醒循环同步（默认推荐外部调度）")
    p.add_argument("--interval", type=int, default=300)
    sub.add_parser("serve", help="启动只读 MCP 服务器（stdio）")

    p = sub.add_parser("doctor", help="环境体检（依赖/数据源/LLM/Outlook/备份）")

    from .email.local_setup import add_commands, run_command
    add_commands(sub)
    args, unknown = ap.parse_known_args(argv)
    if args.cmd == "outlook":
        if unknown:
            ap.error("unexpected arguments to outlook command")
        return run_command(args)
    if args.version:
        print("aimem %s" % __version__)
        return 0
    if not args.cmd:
        ap.print_help()
        return 0

    cfg = Config.load()

    if args.cmd == "init":
        cfg.save()
        from .db import connect, init_db
        conn = connect(cfg.db_path)
        init_db(conn)
        conn.close()
        print("initialized: %s (db: %s)" % (cfg.home, cfg.db_path))
        return 0

    if args.cmd == "sync":
        from .scheduler import sync, digest, refresh_local_index
        from .sync_lock import SyncBusy, sync_lock
        try:
            with sync_lock(cfg.db_path):
                s = sync(cfg, sources=args.sources, full=args.full)
                if args.digest:
                    s["digest"] = digest(cfg)
                if (cfg.embedding or {}).get("provider") == "local-bge":
                    print("embedding:", _j(refresh_local_index(cfg)))
        except SyncBusy as exc:
            print(str(exc))
            return 75
        for name, st in s["sources"].items():
            print("[%s] files=%s parsed=%s skipped=%s errors=%s candidates=%s"
                  " inserted=%s"
                  % (name, st.get("files"), st.get("parsed"), st.get("skipped"),
                     st.get("errors"), st.get("candidates"), st.get("inserted")))
            for e in st.get("error_samples", []):
                print("   ERR", e)
        if "llm" in s:
            print("llm:", _j(s["llm"]))
        if s.get("email"):
            print("email:", _j(s["email"]))
        if s.get("backup"):
            print("backup:", s["backup"])
        if s.get("digest"):
            d = s["digest"]
            print("digest: promoted=%s merged=%s/%s conflicts_new=%s counts=%s"
                  % (d.get("promoted"), d.get("merged_near_duplicates"),
                     d.get("merged_norm_variants"), d.get("conflicts_new"),
                     json.dumps(d.get("counts", {}), ensure_ascii=False)))
        print("counts:", json.dumps(s.get("counts", {}), ensure_ascii=False),
              "graph:", json.dumps(s.get("graph", {})))
        return 0

    if args.cmd == "digest":
        from .scheduler import digest
        print(_j(digest(cfg)))
        return 0

    if args.cmd == "status":
        from .mcp_server import Api
        st = Api(cfg).status()
        print(_j(st) if args.json else
              "db: %s (%s bytes)\nlast_sync: %s\ntokenizer: %s mcp: %s\n"
              "llm: %s\nlast_backup: %s\ncounts: %s"
              % (st["db_path"], st["db_bytes"], st["last_sync"],
                 st["tokenizer"], st["mcp_sdk"], st.get("llm", "disabled"),
                 st.get("last_backup"), json.dumps(st["counts"], ensure_ascii=False)))
        return 0

    if args.cmd == "evidence":
        from contextlib import closing
        from .db import connect, init_db
        from .retrieval import search_evidence
        with closing(connect(cfg.db_path)) as conn:
            init_db(conn)
            print(_j(search_evidence(conn, args.query, source_type=args.source_type,
                                     source_id=args.source_id, limit=args.limit)))
        return 0

    if args.cmd == "decision":
        from contextlib import closing
        from .db import connect, init_db
        from . import decisions
        with closing(connect(cfg.db_path)) as conn:
            init_db(conn)
            with conn:
                decisions.init(conn)
                if args.decision_action == "show":
                    result = decisions.get_issue(conn, args.project, args.issue)
                else:
                    from . import backup
                    result = decisions.retract_evidence(conn, args.evidence_id)
                    backup.record_decision_revocation(cfg, args.evidence_id)
        print(_j(result))
        return 0

    if args.cmd == "search":
        from .db import connect, init_db
        from .ledger import MemoryStore
        from . import embed
        conn = connect(cfg.db_path)
        init_db(conn)
        store = MemoryStore(conn)
        try:
            rows = embed.fused_search(cfg, store, args.query, scope=args.scope,
                                      as_of=args.as_of, status=args.status,
                                      limit=args.limit)
        except Exception:
            rows = store.search(args.query, status=args.status, scope=args.scope,
                                as_of=args.as_of, limit=args.limit)
        if args.json:
            print(_j(rows))
            return 0
        for r in rows:
            print("%s | %s | scope=%s conf=%.2f | %s"
                  % (r["memory_id"][:10], r["status"], r["scope"],
                     r["confidence"] or 0, r["value"]))
        print("(%d hits)" % len(rows))
        return 0

    if args.cmd == "review":
        from .db import connect, init_db
        from .ledger import MemoryStore
        from . import backup
        conn = connect(cfg.db_path)
        init_db(conn)
        store = MemoryStore(conn, journal=backup.journaler(cfg))
        if args.rop == "list":
            rows = store.pending(args.limit) if args.status == "candidate" else [
                dict(r) for r in conn.execute(
                    "SELECT * FROM memory WHERE status=? ORDER BY confidence DESC"
                    " LIMIT ?", (args.status, args.limit))]
            if args.json:
                print(_j(rows))
                return 0
            for r in rows:
                print("%s | %s | conf=%.2f | src=%s scope=%s | %s"
                      % (r["memory_id"][:10], r["status"], r["confidence"] or 0,
                         r["source_type"], r["scope"], r["value"]))
            print("(%d rows)" % len(rows))
            return 0
        if args.rop == "show":
            print(_j(store.get(args.memory_id) or {"error": "not found"}))
            return 0
        if args.rop == "decide":
            fn = {"promote": store.promote, "reject": store.reject,
                  "retract": store.retract}[args.action]
            ok = fn(args.id, note=args.note)
            print("%s %s: %s" % (args.action, args.id, "ok" if ok else "no-op"))
            return 0
        if args.rop == "approve":
            n = 0
            for r in store.pending(1000):
                if (r["confidence"] or 0) >= args.min_confidence and (
                        not args.source or r["source_type"] == args.source):
                    if store.promote(r["memory_id"]):
                        n += 1
            print("promoted %d" % n)
            return 0
        if args.rop == "conflicts":
            if args.triage:
                from . import scheduler as sched_mod
                out = sched_mod.triage_conflicts(cfg, conn)
                print("初筛 %d 对：自动解决 %d（不同维度共存），保留 %d，失败 %d"
                      % (out["triaged"], out["auto_resolved"],
                         len(out["kept_pending"]), out["errors"]))
                for k in out["kept_pending"]:
                    print("  [保留 %s] %s  |  %s  (%s)"
                          % (k["verdict"], k["values"][0], k["values"][1],
                             "/".join(str(x) for x in k["dimensions"] if x)))
                if not out["kept_pending"] and out["triaged"]:
                    print("（无真矛盾，全部为不同维度共存）")
            if args.resolve:
                cur = conn.execute(
                    "UPDATE conflict SET resolved=1 WHERE memory_id_a=? AND memory_id_b=?",
                    tuple(sorted(args.resolve)))
                conn.commit()
                print("resolved: %s" % bool(cur.rowcount))
                return 0
            rows = [dict(r) for r in conn.execute(
                "SELECT c.*, a.value AS value_a, b.value AS value_b,"
                " a.memory_id AS id_a, b.memory_id AS id_b"
                " FROM conflict c JOIN memory a ON a.memory_id = c.memory_id_a"
                " JOIN memory b ON b.memory_id = c.memory_id_b"
                " WHERE c.resolved = 0 ORDER BY c.detected_at DESC LIMIT ?",
                (args.limit,))]
            if not rows:
                print("(无未解决矛盾)")
                return 0
            for r in rows:
                print("[%s/%s] %s\n  A %s %s\n  B %s %s"
                      % (r["predicate"], r["scope"], r["detected_at"][:19],
                         r["id_a"][:10], r["value_a"],
                         r["id_b"][:10], r["value_b"]))
            print("(%d 对；错误方用 aimem review decide --id X --action retract 撤回，"
                  "然后 --resolve A B 标记解决)" % len(rows))
            return 0
        if args.rop == "batch":
            rows = [dict(r) for r in conn.execute(
                "SELECT memory_id, status FROM memory WHERE batch_id=?"
                " AND status IN ('active','candidate')", (args.id,))]
            n = 0
            for r in rows:
                if store.retract(r["memory_id"], note="batch-retract:" + args.id):
                    n += 1
            print("batch %s: retracted %d / %d" % (args.id, n, len(rows)))
            return 0
        return 0

    if args.cmd == "graph":
        from . import graph
        from .db import connect, init_db
        conn = connect(cfg.db_path)
        init_db(conn)
        if args.export:
            path = graph.export(conn, args.export, fmt=args.fmt)
            print("exported: %s" % path)
            return 0
        if args.rebuild:
            print(_j(graph.rebuild(conn, business_relations=cfg.graph_business_relations)))
            return 0
        res = graph.query(conn, node=args.node, rel=args.rel, depth=args.depth,
                          evidence_only=args.evidence_only, include_user=args.through_user,
                          history=args.history)
        if args.json:
            print(_j(res))
            return 0
        for n in res["nodes"]:
            print("N %s [%s] %s" % (n["node_id"][:10], n["kind"], n["name"]))
        for e in res["edges"]:
            print("E %s -%s-> %s" % (e["src"][:10], e["rel"], e["dst"][:10]))
        return 0

    if args.cmd == "entity":
        from .db import connect, init_db
        from . import entity
        conn = connect(cfg.db_path)
        init_db(conn)
        if args.alias or args.unalias:
            kind, alias, *target = args.alias or args.unalias
            try:
                entity.set_typed_alias(conn, kind, alias, target[0] if target else None)
            except ValueError as exc:
                print(str(exc), file=sys.stderr)
                return 2
            from . import graph as _g
            print(_j(_g.rebuild(conn, business_relations=cfg.graph_business_relations)))
            return 0
        if args.merge:
            alias, canonical = args.merge
            ok = entity.merge(conn, alias, canonical)
            from . import graph as _g
            stats = _g.rebuild(conn, business_relations=cfg.graph_business_relations)
            print("merge %s -> %s: %s\ngraph: %s" % (alias, canonical, ok, _j(stats)))
            return 0
        if args.rebuild:
            print(_j(entity.rebuild_aliases(conn)))
            return 0
        print(_j(entity.stats(conn)))
        return 0

    if args.cmd == "backup":
        from . import backup
        print(backup.snapshot(cfg, reason=args.reason))
        return 0

    if args.cmd == "restore":
        from . import backup
        print(_j(backup.restore(cfg, args.path, replay=not args.no_replay)))
        return 0

    if args.cmd == "index":
        from .db import connect, init_db
        from . import embed
        conn = connect(cfg.db_path)
        init_db(conn)
        print(_j(embed.build(cfg, conn)))
        return 0

    if args.cmd == "retention":
        from .db import connect, init_db
        conn = connect(cfg.db_path)
        init_db(conn)
        days = args.days if args.days is not None else int(cfg.retention_days or 0)
        if days <= 0:
            print("retention 未启用（retention_days=0）。用 --days N [--apply] 执行；"
                  "台账记忆永不删，只清原始证据。")
            return 0
        cutoff = datetime.now(timezone.utc).isoformat(timespec="seconds")
        from datetime import timedelta
        cutoff = (datetime.now(timezone.utc)
                  - timedelta(days=days)).isoformat(timespec="seconds")
        from . import decisions
        decisions.init(conn)
        eligible = ("created_at < ? AND NOT EXISTS (SELECT 1 FROM decision_event d"
                    " WHERE d.evidence_id=evidence.evidence_id)")
        total = conn.execute("SELECT COUNT(*) FROM evidence WHERE " + eligible, (cutoff,)).fetchone()[0]
        if not args.apply:
            sample = [dict(r) for r in conn.execute(
                "SELECT evidence_id, source_type, created_at FROM evidence"
                " WHERE " + eligible + " ORDER BY created_at LIMIT 5", (cutoff,))]
            print("dry-run: %d 条证据早于 %dd（--apply 执行）" % (total, days))
            for s in sample:
                print("  %s %s %s" % (s["evidence_id"][:10], s["source_type"],
                                       str(s["created_at"])[:19]))
            return 0
        ids = [r[0] for r in conn.execute(
            "SELECT evidence_id FROM evidence WHERE " + eligible, (cutoff,))]
        for eid in ids:
            conn.execute("DELETE FROM memory_evidence WHERE evidence_id=?", (eid,))
            for rid in [r[0] for r in conn.execute(
                    "SELECT rowid FROM evidence_fts WHERE evidence_id=?", (eid,))]:
                conn.execute("DELETE FROM evidence_fts WHERE rowid=?", (rid,))
            conn.execute("DELETE FROM evidence WHERE evidence_id=?", (eid,))
        conn.commit()
        print("pruned %d evidence rows（记忆保留，仅清原始证据）" % len(ids))
        return 0

    if args.cmd == "watch":
        from .scheduler import watch
        watch(cfg, interval_s=args.interval)
        return 0

    if args.cmd == "serve":
        from .mcp_server import serve
        serve(cfg)
        return 0

    if args.cmd == "doctor":
        from .db import connect, init_db
        from .email.outlook_com import check_available
        from .extract.registry import discover_files
        from . import tokenizer
        print("aimem %s | python %d.%d.%d" % (
            __version__, sys.version_info.major, sys.version_info.minor,
            sys.version_info.micro))
        print("home:", cfg.home, "| db:", cfg.db_path,
              "(exists)" if os.path.exists(cfg.db_path) else "(not created)")
        print("tokenizer:", tokenizer.backend_name())
        try:
            c = connect(":memory:")
            c.execute("CREATE VIRTUAL TABLE t USING fts5(x)")
            print("fts5: ok")
            c.close()
        except Exception as e:
            print("fts5: FAIL", e)
        try:
            import mcp
            print("mcp sdk:", getattr(mcp, "__version__", "unknown"))
        except ImportError:
            print("mcp sdk: not installed (serve 需要: pip install 'mcp>=1.28,<2')")
        # LLM（知识图谱提取用）
        if (cfg.llm or {}).get("enabled"):
            try:
                from . import llm
                ep = llm.resolve(cfg.llm)
                print("llm: %s @ %s [provider=%s]" % (
                    ep["model"], ep["base_url"], cfg.llm.get("provider") or "env/显式"))
            except Exception as e:
                print("llm: FAIL", str(e)[:200])
        else:
            print("llm: disabled")
        try:
            from . import backup
            lb = backup.latest_backup(cfg)
            print("backup:", lb.name if lb else "(none yet)")
        except Exception:
            pass
        for name, root in cfg.sources.items():
            try:
                files = discover_files(name, root)
                print("source %-11s %s (%d files)" % (name, root, len(files)))
            except Exception as e:
                print("source %-11s %s ERR %s" % (name, root, e))
        print("outlook:", _j(check_available()))
        return 0

    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
