"""通用工具：时间归一化、确定性 ID、截断。"""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def parse_ts(value):
    """解析各种时间戳；Claude/Codex 的 ISO 带 Z 后缀，Python fromisoformat 不认，先归一化。"""
    if not value:
        return None
    s = str(value).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = None
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        for fmt in ("%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(s, fmt)
                break
            except ValueError:
                continue
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def iso(dt) -> str | None:
    return dt.isoformat(timespec="seconds") if dt else None


def stable_id(*parts) -> str:
    """确定性 ID：同一条事实重复提取得到同一个 ID，保证幂等。"""
    blob = "\x1f".join("" if p is None else str(p) for p in parts)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:20]


def content_hash(text) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:16]


def clip(text, n: int = 400) -> str:
    if text is None:
        return ""
    t = " ".join(str(text).split())
    return t if len(t) <= n else t[: n - 1] + "…"
