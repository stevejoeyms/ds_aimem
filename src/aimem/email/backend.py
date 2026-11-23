"""邮件后端数据结构与接口约定。"""
from __future__ import annotations

from dataclasses import dataclass, asdict


@dataclass
class EmailHit:
    entry_id: str
    subject: str = ""
    sender: str = ""
    received: str = ""
    excerpt: str = ""
    folder: str = ""


@dataclass
class EmailFull:
    entry_id: str
    subject: str = ""
    sender: str = ""
    to: str = ""
    received: str = ""
    body: str = ""
    folder: str = ""


OUTLOOK_HINT = (
    "经典 Outlook 需在本机安装并可运行；pywin32 需安装（pip install pywin32）；"
    "新版 Outlook(olk.exe) 不支持 COM 自动化。首次读邮件可能弹出"
    "「允许程序访问 Outlook」提示，需放行（对象模型防护，视杀软/Trust Center 状态而定）。"
)


class EmailBackend:
    """约定接口：search / read。COM、Graph、PST 后端都实现它。"""

    def search(self, query: str, folder: str, days: int, limit: int) -> list:
        raise NotImplementedError

    def read(self, entry_id: str, max_chars: int = 8000) -> EmailFull:
        raise NotImplementedError

    def close(self) -> None:
        pass
