"""运行时新鲜度自检（R-EMAIL-10）。

根因背景：长驻 stdio MCP 进程不会热加载已 import 的模块。磁盘代码改对了，
运行中的服务仍可能跑旧代码（mail-history-backfill 归档后 MCP 链路仍走旧调度器、
schema_version 被旧 db 模块写回 '4'，均为同一根因）。

机制：启动时对关键模块算内容 SHA-256（内存指纹），status 时重算磁盘指纹对比。
不一致只报告 stale_runtime=true，不自动重启、不拒绝服务——重启是有损操作，
决定权留给用户/宿主。用内容哈希而非 mtime：OneDrive 同步会改 mtime 造成误报。
"""
from __future__ import annotations

import hashlib
from pathlib import Path

# 关键模块：调度与回填链路 + schema + 运行时入口。改动任何一个都需要重启。
_CRITICAL_RELS = (
    "scheduler.py", "promote_policy.py", "redact.py", "ledger.py", "mcp_server.py",
    "db.py",
    "email/backfill.py",
    "email/plan_spec.py",
    "email/migrate.py",
    "email/progress.py",
    "email/outlook_com.py",
)


def _pkg_root() -> Path:
    return Path(__file__).resolve().parent


def disk_fingerprint(root: Path | None = None) -> str:
    """关键模块当前磁盘内容的联合指纹（含 plugin_runtime.py / sync_receipt.py）。"""
    root = root or _pkg_root()
    files = [root / rel for rel in _CRITICAL_RELS]
    plugin = root.parent.parent
    if (plugin / "dsh-plugin").is_dir():
        plugin /= "dsh-plugin"
    files.extend(plugin / name for name in ("plugin_runtime.py", "sync_receipt.py", "mail_job.py", "outlook-tree.ps1"))
    h = hashlib.sha256()
    for fp in sorted(files, key=lambda p: str(p)):
        h.update(str(fp.name).encode("utf-8"))
        h.update(b"\0")
        try:
            h.update(fp.read_bytes())
        except OSError:
            h.update(b"<missing>")
        h.update(b"\0")
    return h.hexdigest()


def memory_fingerprint(root: Path | None = None) -> str:
    """本进程启动时冻结的指纹。首次调用时计算并缓存（进程生命周期内不变）。"""
    global _MEM_FINGERPRINT
    if _MEM_FINGERPRINT is None:
        _MEM_FINGERPRINT = disk_fingerprint(root)
    return _MEM_FINGERPRINT


_MEM_FINGERPRINT: str | None = None


def freshness(conn, root: Path | None = None) -> dict:
    """status 用：对比内存指纹与磁盘指纹，返回 stale_runtime 与建议。"""
    mem = memory_fingerprint(root)
    disk = disk_fingerprint(root)
    stale = mem != disk
    out = {"stale_runtime": stale,
           "code_fingerprint": mem[:8],
           "disk_fingerprint": disk[:8]}
    if stale:
        out["hint"] = ("插件代码在本进程启动后被修改；请重启 aimem 插件运行时"
                       "（面板开关或重启 DSH）使新代码生效。")
    return out


def record_startup(conn):
    """Only the long-lived worker publishes its identity. Status reads do not write."""
    with conn:
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('runtime_code_fingerprint', ?)",
                     (memory_fingerprint(),))
