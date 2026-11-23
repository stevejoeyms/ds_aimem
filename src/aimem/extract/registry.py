"""数据源注册表：发现文件 + 分发解析。"""
from __future__ import annotations

from pathlib import Path

from . import claude_code, codex, copilot_cli, dsh, generic, kiro, metabuddy, vscode_copilot

PARSERS = {
    "claude_code": lambda p: claude_code.parse_file(p, "claude_code"),
    "qoder": lambda p: claude_code.parse_file(p, "qoder"),
    "qoder_cn": lambda p: claude_code.parse_file(p, "qoder_cn"),
    "codex": codex.parse_file,
    "kiro": kiro.parse_session_dir,
    "dsh": dsh.parse_session_dir,
    "vscode_copilot": vscode_copilot.parse_db,
    "metabuddy": metabuddy.parse_file,
    "copilot_cli": copilot_cli.parse_file,
    "generic_jsonl": generic.parse_jsonl,
    "generic_md": lambda p: generic.parse_markdown(p),
    "generic_xlsx": generic.parse_xlsx,
}


SKIP_DIRS = {"node_modules", ".git", "__pycache__", ".venv", "venv",
               ".idea", ".vscode", ".dsh", ".aimem", ".cache", "dist", "build"}


def _rglob(root, exts) -> list:
    """递归收集文档文件：跳过噪音目录；路径约束在 root 内（防链接逃逸）。"""
    root = Path(root)
    root_r = root.resolve()
    out = []
    for p in root.rglob("*"):
        try:
            if p.suffix.lower() not in exts:
                continue
            if any(part in SKIP_DIRS for part in p.parts):
                continue
            rp = p.resolve()
            if root_r != rp and root_r not in rp.parents:
                continue   # 链接/连接点逃逸
            out.append(p)
        except OSError:
            continue
    return sorted(out)


def discover_files(source: str, root) -> list:
    root = Path(root)
    if not root.exists():
        return []
    if source in ("claude_code", "qoder", "qoder_cn"):
        return sorted(root.glob("*/*.jsonl"))
    if source == "codex":
        return sorted(root.glob("*/*/*/*.jsonl")) + sorted(root.glob("*/*/*/*.jsonl.zst"))
    if source == "kiro":
        return sorted({p.parent for p in root.glob("*/*/messages.jsonl")})
    if source == "dsh":
        return sorted(p for p in root.glob("*/session-*") if p.is_dir())
    if source == "vscode_copilot":
        db = root / "session-store.db"
        return [db] if db.exists() else []
    if source == "metabuddy":
        return sorted(p for p in root.rglob("*") if p.is_file()
                      and p.suffix in (".json", ".jsonl", ".md"))
    if source == "copilot_cli":
        return sorted(root.glob("*.json"))
    if source == "generic_jsonl":
        return sorted(root.glob("*.jsonl"))
    if source == "generic_md":
        return _rglob(root, {".md", ".txt"})
    if source == "generic_xlsx":
        return _rglob(root, {".xlsx"})
    return []


def file_fingerprint(source: str, fp) -> tuple:
    """返回 (记录键, size, mtime)。"""
    fp = Path(fp)
    if source == "kiro":
        mf = fp / "messages.jsonl"
        if mf.exists():
            st = mf.stat()
            return str(fp), st.st_size, st.st_mtime
        return str(fp), 0, 0.0
    if source == "dsh":
        for name in ("session.v4.jsonl.zstd", "session.jsonl.zstd",
                     "session.v4.jsonl", "session.jsonl"):
            mf = fp / name
            if mf.exists():
                st = mf.stat()
                return str(fp), st.st_size, st.st_mtime
        return str(fp), 0, 0.0
    if source == "vscode_copilot":
        # db + wal 合并指纹（WAL 未 checkpoint 时 db mtime 不变）
        total, mtime = 0, 0.0
        for p in (fp, Path(str(fp) + "-wal")):
            if p.exists():
                st = p.stat()
                total += st.st_size
                mtime = max(mtime, st.st_mtime)
        return str(fp), total, mtime
    st = fp.stat()
    return str(fp), st.st_size, st.st_mtime


def parse_session(source: str, fp):
    """返回 Session / Session 列表 / None（不可解析）。"""
    fn = PARSERS.get(source)
    if fn is None:
        raise ValueError("unknown source: %s" % source)
    return fn(fp)
