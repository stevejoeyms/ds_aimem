"""会话日志的消息级游标：只处理新增消息，文件被改写就整份重来。

- 游标只记录“这份文件上次成功处理到第几条消息 + 前缀指纹”，不是事实源；
- 追加消息 -> 前缀指纹不变 -> 只处理新增部分；
- 文件被改写 / 变短 / 前缀对不上 -> 回退整份重解析（幂等证据 ID 保证不重复）；
- 处理抛异常时调用方必须 clear()，下次整份重来，绝不跳过没落库的消息。
"""
from __future__ import annotations

import hashlib

from .util import now_iso


def _digest(messages) -> str:
    h = hashlib.sha256()
    for m in messages:
        h.update(str(m.locator or "").encode("utf-8", "replace"))
        h.update(b"\x1f")
        h.update(str(m.text or "").encode("utf-8", "replace"))
        h.update(b"\x1e")
    return h.hexdigest()


def _flat(sessions) -> list:
    return [m for s in sessions for m in s.messages]


def plan(conn, key, sessions) -> dict:
    """返回 {skip: {session_index: n}, total, resume, full}。"""
    flat = _flat(sessions)
    total = len(flat)
    row = conn.execute("SELECT msgs, prefix_hash FROM msg_cursor WHERE path=?",
                       (key,)).fetchone()
    if not row or not row["msgs"] or row["msgs"] > total:
        return {"skip": {}, "total": total, "resume": 0, "full": True}
    if _digest(flat[:row["msgs"]]) != row["prefix_hash"]:
        return {"skip": {}, "total": total, "resume": 0, "full": True}
    resume = int(row["msgs"])
    skip, seen = {}, 0
    for index, session in enumerate(sessions):
        count = len(session.messages)
        if seen + count <= resume:
            skip[index] = count
        elif seen < resume:
            skip[index] = resume - seen
        seen += count
    return {"skip": skip, "total": total, "resume": resume, "full": False}


def advance(conn, key, sessions) -> None:
    flat = _flat(sessions)
    conn.execute(
        "INSERT OR REPLACE INTO msg_cursor(path, msgs, prefix_hash, updated_at)"
        " VALUES(?,?,?,?)", (key, len(flat), _digest(flat), now_iso()))
    conn.commit()


def clear(conn, key) -> None:
    conn.execute("DELETE FROM msg_cursor WHERE path=?", (key,))
    conn.commit()


def stats(conn) -> dict:
    row = conn.execute("SELECT COUNT(*) AS n, COALESCE(SUM(msgs),0) AS m"
                       " FROM msg_cursor").fetchone()
    return {"files": row["n"], "messages": row["m"]}
