"""通用兜底适配器：任意 JSONL / Markdown 目录（手动导入笔记等）。"""
from __future__ import annotations

import json
from pathlib import Path

from ..util import clip
from .base import Msg, Session, scope_from_path


def parse_jsonl(path, source: str = "generic_jsonl") -> Session:
    sess = Session(source=source, path=str(path), session_id=Path(path).stem)
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for i, line in enumerate(fh):
            if not line.strip():
                continue
            try:
                o = json.loads(line)
            except Exception:
                continue
            if not isinstance(o, dict):
                continue
            ts = str(o.get("timestamp") or o.get("ts") or o.get("time") or "")
            msg = o.get("message") if isinstance(o.get("message"), dict) else {}
            role = msg.get("role") or o.get("role") or o.get("type") or "user"
            content = msg.get("content", o.get("content", o.get("text", "")))
            texts = []
            if isinstance(content, str):
                texts.append(content)
            elif isinstance(content, list):
                texts += [b.get("text", "") for b in content
                          if isinstance(b, dict) and b.get("type") in ("text", "input_text", "output_text")]
            text = "\n".join(t for t in texts if t)
            if not text:
                continue
            is_user = str(role).lower() in ("user", "human", "human_message")
            if not is_user and str(role).lower() not in ("assistant", "ai", "bot"):
                is_user = True  # 未知角色按用户处理
            sess.add(Msg(role="user" if is_user else "assistant", text=text, ts=ts,
                         is_human=is_user and not text.strip().startswith("<"),
                         locator=str(i)))
    sess.scope = scope_from_path(sess.project)
    return sess


def parse_markdown(path, source: str = "generic_md") -> Session:
    sess = Session(source=source, path=str(path), session_id=Path(path).stem)
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except Exception:
        text = ""
    sess.add(Msg(role="user", text=text, ts="", is_human=True, locator="0"))
    sess.meta["title"] = clip(text, 60)
    return sess


def parse_xlsx(path, source: str = "generic_xlsx") -> Session:
    """xlsx -> 文本会话（每个工作表一条消息，只取前 400 行、3 万字符）。"""
    sess = Session(source=source, path=str(path), session_id=Path(path).stem)
    sess.meta["title"] = Path(path).stem
    try:
        import openpyxl
    except ImportError:
        sess.meta["error"] = "openpyxl 未安装（pip install openpyxl）"
        return sess
    try:
        wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
        for ws in wb.worksheets:
            lines = []
            for row in ws.iter_rows(values_only=True):
                cells = [str(c).strip() for c in row
                         if c is not None and str(c).strip()]
                if cells:
                    lines.append(" | ".join(cells))
                if len(lines) >= 400:
                    break
            text = "\n".join(lines)[:30000]
            if text:
                sess.add(Msg(role="user", text="【工作表 %s】\n%s" % (ws.title, text),
                             ts="", is_human=True, locator=ws.title))
        wb.close()
    except Exception as e:
        sess.meta["error"] = "xlsx 解析失败: %s" % e
    return sess


def parse_chat_json(path, source: str) -> Session:
    """通用聊天 JSON：{title, messages: [{role, content, ...}]}。
    Copilot CLI chats / MetaBuddy conversation_history 共用（防御式）。"""
    import json
    try:
        o = json.loads(Path(path).read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return None
    if not isinstance(o, dict):
        return None
    arr = o.get("messages") or o.get("turns") or o.get("history")
    if not isinstance(arr, list):
        return None
    sess = Session(source=source, path=str(path), session_id=Path(path).stem)
    sess.meta["title"] = clip(str(o.get("title") or o.get("name") or ""), 120)
    sess.started_at = str(o.get("created_at") or o.get("createdAt") or "")
    for i, m in enumerate(arr):
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or m.get("type") or "user").lower()
        text = m.get("content") or m.get("text") or ""
        if isinstance(text, list):
            text = "\n".join(b.get("text", "") for b in text if isinstance(b, dict))
        if not text:
            continue
        is_user = role in ("user", "human")
        sess.add(Msg(role="user" if is_user else "assistant", text=str(text),
                     ts=str(m.get("created_at") or m.get("timestamp") or ""),
                     is_human=is_user and not str(text).startswith("<"),
                     locator=str(i)))
    return sess if sess.messages else None
