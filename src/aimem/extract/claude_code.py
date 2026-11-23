"""Claude Code 转录解析（Qoder CLI 同构，共用）。

坑（调研确认）：
- 一条 API 消息会拆成多行（同 message.id），按 id 聚合去重；
- user 行的 tool_result 块不是真人输入；isMeta / <system-reminder> 开头是注入；
- 大量噪音行类型（queue-operation / api-request* / file-history-* 等）直接跳过；
- 解析必须防御：字段缺失/漂移不崩溃。
"""
from __future__ import annotations

import json
from pathlib import Path

from ..util import clip, parse_ts, iso
from .base import Msg, Session, scope_from_path

SKIP_TYPES = {
    "queue-operation", "attachment", "file-history-snapshot", "file-history-delta",
    "atis-latch", "api-request-shape", "api-request-blob", "api-request",
    "last-prompt", "ai-title", "mode", "cost-state", "permission-mode",
    "pr-link", "system", "active-leaf", "runtime-config", "file-attachment",
}
NOISE_PREFIX = ("<system-reminder", "<command-name", "[Request interrupted",
                "<local-command", "<bash-input", "<bash-stdout")


def _line_iter(path):
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for i, line in enumerate(fh):
            if line.strip():
                yield i, line


def parse_file(path, source: str = "claude_code") -> Session:
    sess = Session(source=source, path=str(path))
    assistant_parts: dict = {}   # message.id -> {"texts", "tools", "ts", "line"}
    events: list = []            # (line_no, Msg) 按行序回放

    for i, line in _line_iter(path):
        try:
            o = json.loads(line)
        except Exception:
            continue
        if not isinstance(o, dict):
            continue
        t = o.get("type")
        ts = o.get("timestamp") or ""
        if t == "summary":
            sess.meta["title"] = o.get("summary")
            continue
        if t == "workspace-directories":          # Qoder 特有：项目目录来源
            dirs = o.get("directories") or []
            if dirs and not sess.project:
                sess.project = str(dirs[0])
            continue
        if t in SKIP_TYPES or t not in ("user", "assistant"):
            continue
        if not sess.started_at and ts:
            sess.started_at = ts
        if ts:
            sess.ended_at = ts
        cwd = o.get("cwd")
        if cwd and not sess.project:
            sess.project = cwd
        sid = o.get("sessionId")
        if sid and not sess.session_id:
            sess.session_id = sid
        msg = o.get("message") if isinstance(o.get("message"), dict) else {}
        content = msg.get("content")
        human = (o.get("origin") or {}).get("kind") == "human" or ("humanInput" in o)
        hi = o.get("humanInput")
        if isinstance(hi, dict) and hi.get("text"):
            content = hi["text"]

        if t == "user":
            if isinstance(content, str):
                noise = o.get("isMeta") or content.strip().startswith(NOISE_PREFIX)
                events.append((i, Msg(role="user", text=content, ts=ts,
                                      is_human=human or not noise, locator=str(i))))
            elif isinstance(content, list):
                texts = []
                for b in content:
                    if not isinstance(b, dict):
                        continue
                    bt = b.get("type")
                    if bt == "text":
                        texts.append(b.get("text", ""))
                    elif bt == "tool_result":
                        out = b.get("content")
                        if isinstance(out, list):
                            out = "\n".join(x.get("text", "") for x in out
                                             if isinstance(x, dict) and x.get("type") == "text")
                        events.append((i, Msg(role="tool", tool_call_id=b.get("tool_use_id", ""),
                                              tool_output=str(out or ""), ts=ts,
                                              err=bool(b.get("is_error")), locator=str(i))))
                if texts:
                    joined = "\n".join(texts)
                    noise = o.get("isMeta") or joined.strip().startswith(NOISE_PREFIX)
                    events.append((i, Msg(role="user", text=joined, ts=ts,
                                          is_human=human or not noise, locator=str(i))))
        elif t == "assistant":
            mid = msg.get("id") or ("line%d" % i)
            entry = assistant_parts.setdefault(
                mid, {"texts": [], "tools": [], "ts": ts or None, "line": i})
            blocks = content if isinstance(content, list) else (
                [{"type": "text", "text": str(content)}] if content else [])
            for b in blocks:
                if not isinstance(b, dict):
                    continue
                bt = b.get("type")
                if bt == "text" and b.get("text"):
                    entry["texts"].append(b["text"])
                elif bt == "tool_use":
                    entry["tools"].append((b.get("name", "tool"),
                                           json.dumps(b.get("input", {}), ensure_ascii=False),
                                           b.get("id", "")))
                # thinking 块跳过
            if entry["ts"] is None and ts:
                entry["ts"] = ts

    for mid, e in assistant_parts.items():   # dict 保序：按首次出现顺序
        if e["texts"]:
            events.append((e["line"], Msg(role="assistant", text="\n".join(e["texts"]),
                                          ts=e["ts"] or "", locator=str(e["line"]))))
        for name, inp, tid in e["tools"]:
            events.append((e["line"], Msg(role="tool", tool_name=name,
                                          tool_input=clip(inp, 300), tool_call_id=tid,
                                          ts=e["ts"] or "", locator=str(e["line"]))))
    events.sort(key=lambda x: x[0])
    for _, m in events:
        sess.add(m)

    sess.session_id = sess.session_id or Path(path).stem
    sess.scope = scope_from_path(sess.project)
    if sess.meta.get("title") is None and sess.human_messages:
        sess.meta["title"] = clip(sess.human_messages[0].text, 60)
    return sess
