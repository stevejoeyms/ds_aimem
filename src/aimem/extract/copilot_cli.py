"""GitHub Copilot CLI（~/.copilot/chats/*.json）。

本机实测 chats 目录为空；按通用聊天 JSON 形态防御式支持。
"""
from __future__ import annotations

from pathlib import Path

from . import generic


def parse_file(fp, source: str = "copilot_cli"):
    fp = Path(fp)
    if fp.suffix == ".json":
        return generic.parse_chat_json(fp, source=source)
    return None
