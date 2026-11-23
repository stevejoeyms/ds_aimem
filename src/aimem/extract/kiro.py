"""Kiro（AWS AI IDE）会话解析。

布局：~/.kiro/sessions/<hash>/<sess_uuid>/{session.json, messages.jsonl}
messages.jsonl 每行 {"id", "timestamp", "payload"}，payload.type：
  user / assistant / tool_call / tool_result / turn_start / turn_end /
  session_metadata / usage_summary / session_event / agent_note（后六类跳过）。
session.json 提供 title / workspacePaths / createdAt / modelId。
"""
from __future__ import annotations

import json
from pathlib import Path

from ..util import clip
from .base import Msg, Session, scope_from_path

NOISE_PREFIX = ("<session_context", "<user_instructions", "<system-reminder")


def parse_session_dir(sess_dir) -> Session:
    sess_dir = Path(sess_dir)
    sess = Session(source="kiro", path=str(sess_dir))
    sj = sess_dir / "session.json"
    if sj.exists():
        try:
            meta = json.loads(sj.read_text(encoding="utf-8", errors="replace"))
            sess.session_id = str(meta.get("id") or sess_dir.name)
            sess.meta["title"] = meta.get("title")
            sess.meta["model"] = meta.get("modelId")
            wp = meta.get("workspacePaths") or meta.get("rootPaths") or []
            if wp:
                sess.project = str(wp[0])
            sess.started_at = str(meta.get("createdAt") or "")
        except Exception:
            pass
    if not sess.session_id:
        sess.session_id = sess_dir.name

    mf = sess_dir / "messages.jsonl"
    if mf.exists():
        with open(mf, "r", encoding="utf-8", errors="replace") as fh:
            for i, line in enumerate(fh):
                if not line.strip():
                    continue
                try:
                    o = json.loads(line)
                except Exception:
                    continue
                p = o.get("payload") if isinstance(o.get("payload"), dict) else {}
                t = p.get("type")
                ts = o.get("timestamp") or ""
                mid = str(o.get("id") or i)
                if ts and not sess.started_at:
                    sess.started_at = ts
                if ts:
                    sess.ended_at = ts
                if t == "user":
                    text = p.get("content")
                    text = text if isinstance(text, str) else json.dumps(text, ensure_ascii=False) if text else ""
                    noise = text.strip().startswith(NOISE_PREFIX)
                    sess.add(Msg(role="user", text=text, ts=ts, is_human=not noise,
                                 locator=mid))
                elif t == "assistant":
                    text = p.get("content") or ""
                    sess.add(Msg(role="assistant", text=str(text), ts=ts, locator=mid))
                elif t == "tool_call":
                    args = p.get("args")
                    if not isinstance(args, str):
                        args = json.dumps(args, ensure_ascii=False)
                    sess.add(Msg(role="tool", tool_name=str(p.get("toolName") or "tool"),
                                 tool_input=clip(args, 300),
                                 tool_call_id=str(p.get("toolCallId") or ""), ts=ts,
                                 locator=mid))
                elif t == "tool_result":
                    out = p.get("content")
                    out = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False) if out else ""
                    sess.add(Msg(role="tool", tool_output=clip(out, 300),
                                 tool_call_id=str(p.get("toolCallId") or ""),
                                 err=not bool(p.get("success", True)), ts=ts, locator=mid))
                # turn_start/turn_end/session_metadata/usage_summary/session_event/agent_note 跳过
    sess.scope = scope_from_path(sess.project)
    return sess
