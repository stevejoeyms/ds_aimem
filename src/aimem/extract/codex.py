"""Codex CLI rollout 解析。

坑（调研确认）：
- event_msg/user_message 与 response_item/message 内容重复 —— 只读 response_item，防双计；
- 7 天后后台压缩为 .jsonl.zst（zstandard）；无 zstandard 库时优雅跳过；
- role=developer / 以 <user_instructions> 等开头的都是 harness 注入，不是真人；
- function_call.arguments 是 JSON 字符串。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from ..util import clip
from .base import Msg, Session, scope_from_path

INJECT_PREFIX = ("<user_instructions", "<environment_context", "<system-reminder",
                 "<ENVIRONMENT_CONTEXT")
_UUID = re.compile(r"rollout-.*-([0-9a-f-]{36})\.jsonl")


def _iter_lines(path):
    p = str(path)
    if p.endswith(".zst"):
        try:
            import zstandard
        except Exception:
            return None
        with open(p, "rb") as fh:
            text = zstandard.ZstdDecompressor().stream_reader(fh).read()
        return text.decode("utf-8", "replace").splitlines()
    with open(p, "r", encoding="utf-8", errors="replace") as fh:
        return fh.read().splitlines()


def _content_text(items):
    if isinstance(items, str):
        return items
    if not isinstance(items, list):
        return ""
    parts = []
    for it in items:
        if isinstance(it, dict) and it.get("type") in ("input_text", "output_text", "text"):
            parts.append(it.get("text", ""))
    return "\n".join(parts)


def parse_file(path) -> Session:
    lines = _iter_lines(path)
    if lines is None:
        return None  # type: ignore[return-value]
    sess = Session(source="codex", path=str(path))
    m = _UUID.search(Path(path).name)
    if m:
        sess.session_id = m.group(1)

    for i, line in enumerate(lines):
        if not line.strip():
            continue
        try:
            o = json.loads(line)
        except Exception:
            continue
        if not isinstance(o, dict):
            continue
        t = o.get("type")
        ts = o.get("timestamp") or ""
        p = o.get("payload") if isinstance(o.get("payload"), dict) else {}

        if t == "session_meta":
            sess.session_id = p.get("id") or sess.session_id
            sess.project = sess.project or p.get("cwd") or ""
            sess.meta["cli_version"] = p.get("cli_version")
            sess.meta["model_provider"] = p.get("model_provider")
            sess.started_at = sess.started_at or (p.get("timestamp") or ts)
        elif t == "turn_context":
            sess.project = sess.project or p.get("cwd") or ""
        elif t == "compacted":
            sess.meta["compacted"] = sess.meta.get("compacted", 0) + 1
        elif t == "response_item":
            pt = p.get("type")
            if pt == "message":
                role = p.get("role")
                text = _content_text(p.get("content"))
                if role == "user":
                    inject = text.strip().startswith(INJECT_PREFIX)
                    sess.add(Msg(role="user", text=text, ts=ts, is_human=not inject,
                                 locator=str(i)))
                elif role == "assistant":
                    sess.add(Msg(role="assistant", text=text, ts=ts, locator=str(i)))
                # developer / system -> 跳过（注入）
            elif pt in ("function_call", "custom_tool_call", "local_shell_call"):
                name = p.get("name") or pt
                args = p.get("arguments")
                if args is None:
                    args = json.dumps(p.get("action") or {}, ensure_ascii=False)
                sess.add(Msg(role="tool", tool_name=str(name), tool_input=clip(str(args), 300),
                             tool_call_id=str(p.get("call_id") or ""), ts=ts, locator=str(i)))
            elif pt in ("function_call_output", "custom_tool_call_output",
                        "local_shell_call_output"):
                out = p.get("output")
                if not isinstance(out, str):
                    out = json.dumps(out, ensure_ascii=False)
                sess.add(Msg(role="tool", tool_output=clip(out, 300),
                             tool_call_id=str(p.get("call_id") or ""), ts=ts,
                             locator=str(i)))
            # reasoning（密文）跳过
        # event_msg / world_state / token_usage_record 跳过（与 response_item 重复）
        if ts:
            sess.ended_at = ts

    sess.scope = scope_from_path(sess.project)
    if not sess.started_at and sess.messages:
        sess.started_at = sess.messages[0].ts
    return sess
