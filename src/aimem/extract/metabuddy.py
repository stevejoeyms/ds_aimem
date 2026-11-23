"""MetaBuddy（~/.metabuddy）。

本机实测 conversation_history / kb 为空（安装未产生会话，WebView 存储也空）。
适配器 best-effort：.json（messages/turns 数组）/ .jsonl / .md 三种形态，
将来一有数据即可入库。
"""
from __future__ import annotations

from pathlib import Path

from . import generic


def parse_file(fp, source: str = "metabuddy"):
    fp = Path(fp)
    if fp.suffix == ".md":
        return generic.parse_markdown(fp, source=source)
    if fp.suffix == ".jsonl":
        return generic.parse_jsonl(fp, source=source)
    if fp.suffix == ".json":
        return generic.parse_chat_json(fp, source=source)
    return None
