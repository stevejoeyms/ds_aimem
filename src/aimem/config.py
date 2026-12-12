"""配置：默认 ~/.aimem，AIMEM_HOME 可覆盖；config.json 简单可读。

LLM 模型来自 DSH 的模型目录：llm.provider / llm.model 是可选的 pin（两个都有才
生效），不写就跟随 DSH 当前选择。插件用宿主 ctx.llm 调用，aimem 只保存“要不要
消化 / 允许哪些来源外发”这类偏好；auto_promote_threshold 只是核心/CLI 的配置文件项，
面板和 MCP 不再暴露。base_url / api_key 永不允许，旧配置里的这两个键会被清除。
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path


def default_home() -> Path:
    env = os.environ.get("AIMEM_HOME")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".aimem"


def _appdata() -> Path:
    env = os.environ.get("APPDATA")
    if env:
        return Path(env)
    return Path.home() / "AppData" / "Roaming"


@dataclass
class Config:
    home: Path = field(default_factory=default_home)
    db_path: Path = None  # type: ignore[assignment]
    tokenizer: str = "auto"                # auto -> jieba 可用则用，否则 bigram
    auto_promote_threshold: float = 0.0    # 0 = 全自动生效；仅配置文件/CLI，面板不再写
    quality: dict = field(default_factory=dict)
    email_auto_promote: bool = True
    max_body_chars: int = 8000
    sources: dict = field(default_factory=lambda: {
        "claude_code": str(Path.home() / ".claude" / "projects"),
        "codex": str(Path.home() / ".codex" / "sessions"),
        "kiro": str(Path.home() / ".kiro" / "sessions"),
        "qoder": str(Path.home() / ".qoder" / "projects"),
        "qoder_cn": str(Path.home() / ".qoder-cn" / "projects"),
        "dsh": str(Path.home() / ".dsh" / "sessions"),
        "vscode_copilot": str(_appdata() / "Code" / "User" / "globalStorage"
                              / "github.copilot-chat"),
        "metabuddy": str(Path.home() / ".metabuddy" / "conversation_history"),
        "copilot_cli": str(Path.home() / ".copilot" / "chats"),
    })
    email: dict = field(default_factory=lambda: {
        "backend": "outlook_com",
        "default_folder": "Inbox",
        "default_days": 30,
        "sync_enabled": True,     # hourly sync 收尾顺带增量收新邮件（COM 失败静默跳过）
        "sync_folder": "Inbox",
        "sync_days": 3,
    })
    serve: dict = field(default_factory=lambda: {
        "default_scope": "global",
        "default_limit": 8,
    })
    llm: dict = field(default_factory=lambda: {
        "enabled": False,
        "timeout_s": 90,
        "max_batch_chars": 6000,
        "allowed_sources": [],     # 仅明确列出的采集源可发送给抽取模型
        "concurrency": 4,          # LLM 提取并发数（写库仍串行加锁）
        "extract": {
            "enabled": True,
            "exclude_sources": ["email_outlook", "generic_xlsx"],
        },
        # 实体/关系抽取（封闭本体）。模型同样来自 DSH 目录，不单独指定端点。
        "extract_kg": {"enabled": True},
    })
    preferences: dict = field(default_factory=lambda: {
        "enabled": True,             # 关闭后不生成偏好快照、不注入会话
    })
    embedding: dict = field(default_factory=lambda: {
        "enabled": True,             # 端点不支持 /embeddings 会自动降级
        "base_url": "",
        "api_key": "",
        "model": "",
    })
    backup: dict = field(default_factory=lambda: {
        "keep": 7,
        "daily": True,
    })
    decisions: dict = field(default_factory=lambda: {"projects": {}})
    graph_business_relations: bool = True
    retention_days: int = 0          # evidence 保留天数；0 = 不清理（默认只 dry-run 报告）

    def __post_init__(self):
        if self.db_path is None:
            self.db_path = self.home / "memory.db"

    @classmethod
    def load(cls) -> "Config":
        cfg = cls()
        f = cfg.home / "config.json"
        if f.exists():
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
            except Exception:
                data = {}
            for k, v in data.items():
                if k == "db_path" and v:
                    cfg.db_path = Path(v).expanduser()
                elif k == "home" and v:
                    cfg.home = Path(v).expanduser()
                elif hasattr(cfg, k):
                    setattr(cfg, k, v)
        return cfg

    def save(self) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        data = {
            "db_path": str(self.db_path),
            "tokenizer": self.tokenizer,
            "auto_promote_threshold": self.auto_promote_threshold,
            "quality": self.quality,
            "email_auto_promote": self.email_auto_promote,
            "max_body_chars": self.max_body_chars,
            "sources": self.sources,
            "email": self.email,
            "serve": self.serve,
            "llm": self.llm,
            "preferences": self.preferences,
            "embedding": self.embedding,
            "backup": self.backup,
            "retention_days": self.retention_days,
            "graph_business_relations": self.graph_business_relations,
            "decisions": self.decisions,
        }
        (self.home / "config.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
