"""DeepSeek Harness (DSH) 会话解析。

布局：~/.dsh/sessions/<项目slug>/session-<uuid>/{session.v4.,}session.jsonl(.zstd)
行格式：{"type": 事件, "seq": n, "time": epoch_ms, "data": {...}}

要点（本机实测 91 会话/100 文件）：
- session 头行含 id / cwd / createdAt -> 会话身份与项目 scope
- user/message：data.content 为文本块数组；data.source.kind=="user" 才算真人
  （kind=splice 等是压缩/注入回填，不是人说的）
- assistant/message 与 tool/result 的内容藏在 data.message.content
- assistant/chunk / text-chunks / tool-call-chunks 是流式冗余投影，必须跳过防双计
- 同目录 session.v4.jsonl.zstd 与 session.jsonl.zstd 并存时取 v4（迁移双写）
- zstd 压缩；无 zstandard 库时优雅跳过
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from ..util import clip
from .base import Msg, Session, scope_from_path


def _ts(ms):
    try:
        return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc).isoformat(timespec="seconds")
    except Exception:
        return ""


def _iter_lines(path):
    p = str(path)
    if p.endswith(".zstd"):
        try:
            import zstandard
        except ImportError:
            return None
        # stream_reader().read() can return text even when the last frame's
        # payload or checksum is incomplete. Validate each frame before any
        # evidence from the file can be recorded, so the next sync retries it.
        context = zstandard.ZstdDecompressor()
        frame = None
        complete = False
        text = bytearray()
        with open(p, "rb") as fh:
            while chunk := fh.read(32 * 1024):
                while chunk:
                    if frame is None:
                        frame = context.decompressobj()
                    text.extend(frame.decompress(chunk))
                    chunk = frame.unused_data
                    if frame.eof:
                        complete = True
                        frame = None
        if frame is not None or not complete:
            raise ValueError("incomplete DSH zstd frame")
        return text.decode("utf-8", "replace").splitlines()
    with open(p, "r", encoding="utf-8", errors="replace") as fh:
        return fh.read().splitlines()


def _blocks_text(content):
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = []
    for b in content:
        if isinstance(b, dict) and b.get("type") in ("text", "input_text", "output_text"):
            parts.append(b.get("text", ""))
    return "\n".join(p for p in parts if p)


def parse_session_dir(sess_dir) -> Session:
    sess_dir = Path(sess_dir)
    sess = Session(source="dsh", path=str(sess_dir),
                   session_id=sess_dir.name.replace("session-", "", 1))
    candidates = [sess_dir / "session.v4.jsonl.zstd",
                  sess_dir / "session.jsonl.zstd",
                  sess_dir / "session.v4.jsonl",
                  sess_dir / "session.jsonl"]
    fp = next((c for c in candidates if c.exists()), None)
    if fp is None:
        return sess
    lines = _iter_lines(fp)
    if lines is None:
        return sess
    last_call: dict = {}
    for i, line in enumerate(lines):
        if not line.strip():
            continue
        try:
            o = json.loads(line)
        except Exception:
            continue
        t = o.get("type")
        ts = _ts(o.get("time"))
        d = o.get("data") if isinstance(o.get("data"), dict) else {}
        if t == "session":
            src = o if ("id" in o or "cwd" in o) else d   # 头行字段在顶层
            sess.session_id = str(src.get("id") or sess.session_id)
            sess.project = str(src.get("cwd") or "")
            sess.started_at = _ts(src.get("createdAt")) or ts
        elif t == "session/title":
            sess.meta["title"] = clip(str(d.get("title") or ""), 120)
        elif t == "user/message":
            text = _blocks_text(d.get("content"))
            src = d.get("source")
            kind = src.get("kind") if isinstance(src, dict) else src
            is_human = (str(kind or "").lower() in ("user", "human")
                        and not text.strip().startswith("<"))
            sess.add(Msg(role="user", text=text, ts=ts, is_human=is_human,
                         locator=str(d.get("id") or i)))
        elif t == "assistant/message":
            m = d.get("message") if isinstance(d.get("message"), dict) else {}
            text = _blocks_text(m.get("content"))
            if text:
                sess.add(Msg(role="assistant", text=text, ts=ts,
                             locator=str(o.get("seq", i))))
        elif t == "tool/call":
            args = d.get("arguments")
            if not isinstance(args, str):
                args = json.dumps(args, ensure_ascii=False) if args is not None else ""
            key = (d.get("turn"), d.get("step"))
            cid = str(d.get("callId") or ("ts_%s_%s" % key))
            last_call[key] = cid
            sess.add(Msg(role="tool", tool_name=str(d.get("name") or "tool"),
                         tool_input=clip(args, 300), tool_call_id=cid, ts=ts,
                         locator=str(o.get("seq", i))))
        elif t == "tool/result":
            m = d.get("message")
            if isinstance(m, dict):
                out = _blocks_text(m.get("content")) or str(m.get("text") or "")
            elif isinstance(m, str):
                out = m
            else:
                out = ""
            key = (d.get("turn"), d.get("step"))
            sess.add(Msg(role="tool", tool_output=clip(out, 300),
                         tool_call_id=last_call.get(key, ""), ts=ts,
                         locator=str(o.get("seq", i))))
        # chunk / config / step / turn / compaction / request / todo 等全部跳过
        if ts:
            sess.ended_at = ts
    sess.scope = scope_from_path(sess.project)
    return sess
