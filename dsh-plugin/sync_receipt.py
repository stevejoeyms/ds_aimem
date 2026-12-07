"""Durable plugin maintenance receipt. Deliberately contain no excerpts, paths or raw errors."""
from __future__ import annotations

import json
from contextlib import closing

from aimem.db import connect


def record(cfg, report):
    with closing(connect(cfg.db_path)) as conn, conn:
        conn.execute("CREATE TABLE IF NOT EXISTS plugin_sync_receipt ("
                     "id INTEGER PRIMARY KEY CHECK(id=1), latest TEXT NOT NULL, last_success_at TEXT)")
        conn.execute("INSERT INTO plugin_sync_receipt VALUES(1, ?, ?) "
                     "ON CONFLICT(id) DO UPDATE SET latest=excluded.latest, "
                     "last_success_at=coalesce(excluded.last_success_at, plugin_sync_receipt.last_success_at)",
                     (json.dumps(report, ensure_ascii=False),
                      report.get("finished_at") if report["status"] == "ok" else None))


def read(conn):
    exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='plugin_sync_receipt'").fetchone()
    row = conn.execute("SELECT latest,last_success_at FROM plugin_sync_receipt WHERE id=1").fetchone() if exists else None
    return {"latest": json.loads(row[0]), "last_success_at": row[1]} if row else {"latest": None, "last_success_at": None}
