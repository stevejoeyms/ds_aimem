"""Durable plugin maintenance receipt. Deliberately contain no excerpts, paths or raw errors."""
from __future__ import annotations

import json
from contextlib import closing

from aimem.db import connect


def _ensure_columns(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS plugin_sync_receipt ("
                 "id INTEGER PRIMARY KEY CHECK(id=1), latest TEXT NOT NULL, last_success_at TEXT,"
                 " last_attempt_at TEXT, last_error TEXT)")
    cols = {r[1] for r in conn.execute("PRAGMA table_info(plugin_sync_receipt)").fetchall()}
    if "last_attempt_at" not in cols:
        conn.execute("ALTER TABLE plugin_sync_receipt ADD COLUMN last_attempt_at TEXT")
    if "last_error" not in cols:
        conn.execute("ALTER TABLE plugin_sync_receipt ADD COLUMN last_error TEXT")


def record(cfg, report):
    with closing(connect(cfg.db_path)) as conn, conn:
        _ensure_columns(conn)
        attempt_at = report.get("finished_at") or report.get("started_at")
        success_at = report.get("finished_at") if report.get("status") == "ok" else None
        err = None if report.get("status") == "ok" else (report.get("error_type") or report.get("status"))
        # 被动同步（outlook=disabled）不得抹掉最近一次真实邮件运行的进度摘要：
        # 面板依赖 latest.outlook 展示 windows_*/remaining_days/failures。
        # 仅当新回执没有有效邮件段时，继承旧回执的 outlook 段（其余字段照常更新）。
        merged = dict(report)
        new_ol = merged.get("outlook") or {}
        if not isinstance(new_ol, dict) or new_ol.get("status") in (None, "disabled"):
            try:
                row = conn.execute("SELECT latest FROM plugin_sync_receipt WHERE id=1").fetchone()
                if row and row[0]:
                    old_ol = (json.loads(row[0]) or {}).get("outlook")
                    if isinstance(old_ol, dict) and old_ol.get("status") not in (None, "disabled"):
                        merged["outlook"] = old_ol
            except Exception:
                pass
        conn.execute(
            "INSERT INTO plugin_sync_receipt(id, latest, last_success_at, last_attempt_at, last_error)"
            " VALUES(1, ?, ?, ?, ?)"
            " ON CONFLICT(id) DO UPDATE SET latest=excluded.latest,"
            " last_success_at=coalesce(excluded.last_success_at, plugin_sync_receipt.last_success_at),"
            " last_attempt_at=excluded.last_attempt_at,"
            " last_error=excluded.last_error",
            (json.dumps(merged, ensure_ascii=False), success_at, attempt_at, err),
        )


def read(conn):
    exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='plugin_sync_receipt'").fetchone()
    if not exists:
        return {"latest": None, "last_success_at": None, "last_attempt_at": None, "last_error": None}
    cols = {r[1] for r in conn.execute("PRAGMA table_info(plugin_sync_receipt)").fetchall()}
    sel_cols = ["latest", "last_success_at"]
    if "last_attempt_at" in cols:
        sel_cols.append("last_attempt_at")
    if "last_error" in cols:
        sel_cols.append("last_error")
    row = conn.execute(f"SELECT {', '.join(sel_cols)} FROM plugin_sync_receipt WHERE id=1").fetchone()
    if not row:
        return {"latest": None, "last_success_at": None, "last_attempt_at": None, "last_error": None}
    data = dict(zip(sel_cols, row))
    return {
        "latest": json.loads(data["latest"]),
        "last_success_at": data.get("last_success_at"),
        "last_attempt_at": data.get("last_attempt_at"),
        "last_error": data.get("last_error"),
    }
