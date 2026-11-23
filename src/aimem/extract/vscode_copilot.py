"""VS Code Copilot Chat 会话（github.copilot-chat/session-store.db）。

表结构（本机实测）：sessions(id, cwd, repository, branch, summary, ...)
+ turns(id, session_id, turn_index, user_message, assistant_response, timestamp)。
读前拷贝到临时目录（WAL + 避免锁正在运行的 VS Code）。
agent-host.db（sessions_v2 payload 更全但格式复杂）留作 P2。
一个 db 含多个 session -> 返回 Session 列表。
"""
from __future__ import annotations

import shutil
import sqlite3
import tempfile
from pathlib import Path

from .base import Msg, Session, scope_from_path


def parse_db(db_path) -> list:
    db_path = Path(db_path)
    tmpdir = Path(tempfile.mkdtemp(prefix="aimem_vsc_"))
    tmp = tmpdir / "copy.db"
    try:
        shutil.copy2(db_path, tmp)
        wal = Path(str(db_path) + "-wal")
        if wal.exists():
            shutil.copy2(wal, Path(str(tmp) + "-wal"))
    except Exception:
        return []
    conn = sqlite3.connect(str(tmp))
    conn.row_factory = sqlite3.Row
    out: list = []
    try:
        rows = conn.execute(
            "SELECT id, cwd, summary, created_at, updated_at FROM sessions").fetchall()
        for s in rows:
            sess = Session(source="vscode_copilot", path=str(db_path),
                           session_id="vsc_%s" % s["id"])
            sess.project = str(s["cwd"] or "")
            sess.started_at = str(s["created_at"] or "")
            sess.meta["title"] = str(s["summary"] or "")[:120]
            turns = conn.execute(
                "SELECT turn_index, user_message, assistant_response, timestamp"
                " FROM turns WHERE session_id=? ORDER BY turn_index",
                (s["id"],)).fetchall()
            for t in turns:
                ts = str(t["timestamp"] or "")
                um = str(t["user_message"] or "")
                ar = str(t["assistant_response"] or "")
                if um:
                    sess.add(Msg(role="user", text=um, ts=ts,
                                 is_human=not um.strip().startswith("<"),
                                 locator="t%s" % t["turn_index"]))
                if ar:
                    sess.add(Msg(role="assistant", text=ar, ts=ts,
                                 locator="t%s" % t["turn_index"]))
            if sess.messages:
                sess.scope = scope_from_path(sess.project)
                out.append(sess)
    except sqlite3.Error:
        pass
    finally:
        conn.close()
    return out
