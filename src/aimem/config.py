"""配置：默认 ~/.aimem，AIMEM_HOME 可覆盖；config.json 简单可读。

LLM 配置走“DSH 供应商注册表”（通用，不绑死供应商）：
- llm.provider 填 DSH 里的 provider 名（如 dnova / nova / openrouter），
  运行时从 ~/.dsh 配置解析 baseURL / key / model，key 不落 aimem 配置；
- 显式 llm.base_url + llm.api_key 优先（无 DSH 环境的机器直连）；
- DSH 挂载 MCP 时经 env AIMEM_LLM_PROVIDER / AIMEM_LLM_MODEL 注入，优先级最高。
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
    auto_promote_threshold: float = 0.0    # 0 = 全自动生效（社区实践；要人审闸门就调高）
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
        "provider": "",            # DSH provider 名，如 "dnova"；或显式 base_url+api_key
        "base_url": "",
        "api_key": "",
        "model": "",
        "timeout_s": 90,
        "max_batch_chars": 6000,
        "allowed_sources": [],     # 仅明确列出的采集源可发送给抽取模型
        "concurrency": 4,          # LLM 提取并发数（写库仍串行加锁）
        "extract": {
            "enabled": True,
            "exclude_sources": ["email_outlook", "generic_xlsx"],
        },
        # 实体/关系抽取（封闭本体）。provider/model 留空则跟随上面的 llm.provider/model。
        "extract_kg": {"enabled": True, "provider": "", "model": ""},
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
