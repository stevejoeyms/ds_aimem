"""统一会话模型。所有适配器输出 Session，供提取/同步层消费。"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field


@dataclass
class Msg:
    role: str            # user / assistant / tool
    text: str = ""
    ts: str = ""
    is_human: bool = False
    tool_name: str = ""
    tool_input: str = ""
    tool_output: str = ""
    tool_call_id: str = ""
    err: bool = False
    locator: str = ""    # 行号或事件 id，定位证据原文


@dataclass
class Session:
    source: str
    session_id: str = ""
    path: str = ""
    project: str = ""    # cwd / workspace 全路径（若有）
    scope: str = "global"  # 项目 slug（basename）
    started_at: str = ""
    ended_at: str = ""
    messages: list = field(default_factory=list)
    meta: dict = field(default_factory=dict)

    def add(self, m: Msg) -> None:
        self.messages.append(m)

    @property
    def human_messages(self) -> list:
        return [m for m in self.messages
                if m.role == "user" and m.is_human and m.text.strip()]

    @property
    def tool_counts(self) -> Counter:
        c: Counter = Counter()
        for m in self.messages:
            if m.tool_name:
                c[m.tool_name] += 1
        return c


def scope_from_path(p: str) -> str:
    """从 cwd / workspace 路径得到项目 scope slug；无则 global。"""
    p = (p or "").strip().rstrip("/\\")
    if not p:
        return "global"
    name = p.replace("\\", "/").rstrip("/").split("/")[-1]
    return name or "global"
