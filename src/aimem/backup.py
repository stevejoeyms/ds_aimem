"""备份与恢复：VACUUM INTO 一致性快照 + 库外事件日志 + 恢复重放。

- WAL 下直接拷 .db 不安全（SQLite 文档 E1/E2 场景），用 VACUUM INTO 出一致性快照；
- 撤回/拒绝/替代等关键状态事件同步追加到 ~/.aimem/events.jsonl（独立故障域）：
  恢复旧快照后重放事件，保证“已持久化的撤回不复活”——旧快照回滚不掉库外日志；
- 恢复本身先快照当前库（pre-restore），操作可逆；
- 快照按时间戳轮换，保留 N 份（config backup.keep）。
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import time
from pathlib import Path

from .util import now_iso

EVENT_TYPES = ("retract", "reject", "supersede", "batch_retract")


def backups_dir(home) -> Path:
    d = Path(home) / "backups"
    d.mkdir(parents=True, exist_ok=True)
    return d


def journal_path(home) -> Path:
    return Path(home) / "events.jsonl"


def journaler(cfg):
    """返回 journal(type, memory_id, note=None, **extra) 闭包；写失败向调用者报告。"""
    def _journal(event_type, memory_id, note=None, **extra):
        if event_type not in EVENT_TYPES:
            return
        rec = {"ts": now_iso(), "type": str(event_type), "memory_id": str(memory_id)}
        if note:
            rec["note"] = str(note)[:200]
        rec.update(extra)
        with open(journal_path(cfg.home), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return _journal


def record_decision_revocation(cfg, evidence_id: str) -> None:
    """Durably record intent before acknowledging the SQLite correction."""
    _record_evidence_revocation(cfg, "decision_retract", evidence_id)


def record_preference_revocation(cfg, evidence_id: str) -> None:
    """Durable intent for a verified local preference correction."""
    _record_evidence_revocation(cfg, "preference_retract", evidence_id)


def _record_evidence_revocation(cfg, kind, evidence_id):
    cfg.home.mkdir(parents=True, exist_ok=True)
    record = {"ts": now_iso(), "type": kind, "evidence_id": evidence_id}
    with journal_path(cfg.home).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def _safe(s) -> str:
    return "".join(ch for ch in str(s) if ch.isalnum() or ch in "-_")[:24] or "op"


def snapshot(cfg, reason: str = "manual") -> str:
    """一致性快照（VACUUM INTO + quick_check），返回快照路径。"""
    from .db import connect
    stamp = now_iso().replace("-", "").replace(":", "")[:15]
    out = backups_dir(cfg.home) / ("memory-%s-%s.db" % (stamp, _safe(reason)))
    conn = connect(cfg.db_path)
    try:
        conn.execute("VACUUM INTO '%s'" % str(out).replace("'", "''"))
    finally:
        conn.close()
    chk = sqlite3.connect(str(out))
    try:
        ok = chk.execute("PRAGMA quick_check").fetchone()[0]
    finally:
        chk.close()
    if ok != "ok":
        try:
            out.unlink()
        except Exception:
            pass
        raise RuntimeError("backup quick_check failed: %s" % ok)
    prune(cfg)
    return str(out)


def prune(cfg) -> int:
    keep = int((cfg.backup or {}).get("keep", 7))
    files = sorted(backups_dir(cfg.home).glob("memory-*.db"))
    removed = 0
    for f in (files[:-keep] if keep > 0 else files):
        try:
            f.unlink()
            removed += 1
        except Exception:
            pass
    return removed


def latest_backup(cfg):
    files = sorted(backups_dir(cfg.home).glob("memory-*.db"))
    return files[-1] if files else None


def daily_hook(cfg) -> str:
    """sync 收尾调用：最新快照超过 24h 补一份。失败静默（备份不阻塞同步）。"""
    try:
        last = latest_backup(cfg)
        if last is None or time.time() - last.stat().st_mtime > 86400:
            return snapshot(cfg, "daily")
    except Exception:
        pass
    return ""


def _stamp_of(path: Path) -> str:
    # 文件名形如 memory-20261123T142030-xxx.db
    name = Path(path).name
    return name.split("-")[1][:15] if "-" in name else ""


def restore(cfg, backup_path, *, replay: bool = True) -> dict:
    """恢复快照 + 重放库外事件日志（关键：让已撤回事实不因回滚复活）。"""
    src = Path(backup_path)
    if not src.exists():
        raise FileNotFoundError(str(src))
    db = Path(cfg.db_path)
    cutoff = _stamp_of(src)
    pre = None
    if db.exists():
        try:
            pre = snapshot(cfg, "pre-restore")
        except Exception:
            pre = None
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(db) + suffix)
        if p.exists():
            p.unlink()
    shutil.copy2(src, db)

    replayed, skipped = 0, 0
    jp = journal_path(cfg.home)
    if jp.exists():
        from .db import connect, init_db
        from .ledger import MemoryStore
        events = []
        for line in jp.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                try:
                    events.append(json.loads(line))
                except Exception:
                    continue
        conn = connect(db)
        init_db(conn)
        store = MemoryStore(conn)          # 重放时不二次记日志
        from . import decisions
        decisions.init(conn)
        for ev in events:
            if not isinstance(ev, dict):
                continue
            if ev.get("type") == "prune_evidence":
                from . import retained
                with conn:
                    retained.apply_prune(conn, ev["records"])
                replayed += 1
                continue
            if not replay:
                continue
            if ev.get("type") == "decision_retract":
                # Idempotent and independent of filenames, timestamps and event existence.
                eid = ev.get("evidence_id")
                if isinstance(eid, str) and eid.strip():
                    with conn:
                        revoked = decisions.retract_evidence(conn, eid)
                    replayed += int(revoked["tombstoned"])
                continue
            if ev.get("type") == "preference_retract":
                from . import dreaming
                eid = ev.get("evidence_id")
                if isinstance(eid, str) and eid.strip():
                    with conn:
                        dreaming.init(conn)
                        replayed += int(dreaming.revoke(conn, eid))
                continue
            # 严格早于快照才跳过；同秒事件宁可重放（撤回幂等，无副作用）
            if cutoff and str(ev.get("ts", "")).replace("-", "").replace(":", "")[:15] < cutoff:
                continue
            mid = ev.get("memory_id")
            typ = ev.get("type")
            row = conn.execute("SELECT status FROM memory WHERE memory_id=?",
                               (mid,)).fetchone() if mid else None
            if row is None:
                skipped += 1
                continue
            ok = False
            if typ in ("retract", "batch_retract") and row["status"] in ("active", "candidate"):
                ok = store.retract(mid, note="replay:" + str(ev.get("note") or typ)[:80])
            elif typ == "reject" and row["status"] == "candidate":
                ok = store.reject(mid, note="replay")
            elif typ == "supersede" and ev.get("superseded_by") and row["status"] in ("active", "candidate"):
                ok = store.supersede(mid, ev["superseded_by"], note="replay")
            if ok:
                replayed += 1
        conn.close()

    from .db import connect, init_db
    from . import graph as _graph
    conn = connect(db)
    init_db(conn)
    from . import preferences
    preferences.write(cfg, conn)
    stats = _graph.rebuild(conn, business_relations=cfg.graph_business_relations)
    conn.close()
    return {"restored_from": str(src), "pre_restore_backup": pre,
            "events_replayed": replayed, "events_skipped": skipped,
            "graph": stats}
