"""敏感信息脱敏：证据锚定之前统一处理，避免凭据明文进台账。

设计约束：
- 锚定校验（quote in body）必须在**原文**上做，redact 只在写库前调用；
- 保留摘要前缀，仍可判断"同一个 token 出现了两次"，但不可还原；
- 幂等：已脱敏文本再跑一次结果不变（不重复包裹）。
"""
from __future__ import annotations

import hashlib
import re

# 形如 KEY=VALUE / KEY: VALUE 的凭据；值至少 16 位以避免误伤普通短词
_ASSIGN = re.compile(
    r"(?P<key>\b[A-Za-z0-9_]{0,60}"
    r"(?:TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|ACCESS_KEY|PRIVATE_KEY|CLIENT_SECRET)"
    r"[A-Za-z0-9_]{0,20})"
    r"(?P<sep>[\"']?\s*[=:]\s*[\"']?)"
    r"(?P<val>[A-Za-z0-9_\-\.\/\+=]{16,})",
    re.I,
)

# 形如 sk-xxxx / ghp_xxxx 的裸密钥
_BARE = re.compile(
    r"(?P<val>\b(?:sk-[A-Za-z0-9_\-]{20,}|ghp_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9\-]{10,}))"
)

_PEM = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S)

REDACTED = re.compile(r"<REDACTED:[0-9a-f]{8}>")


def _tag(value: str) -> str:
    return "<REDACTED:%s>" % hashlib.sha256(value.encode("utf-8", "replace")).hexdigest()[:8]


def redact(text) -> str:
    """把凭据替换为不可还原的摘要标签；对已脱敏文本幂等。"""
    if not text:
        return text if text is None else str(text)
    out = _PEM.sub(lambda m: _tag(m.group(0)), str(text))
    out = _ASSIGN.sub(lambda m: m.group("key") + m.group("sep") + _tag(m.group("val")), out)
    out = _BARE.sub(lambda m: _tag(m.group("val")), out)
    return out


def contains_secret(text) -> bool:
    """是否包含未脱敏的凭据（用于自动裁决的硬拦截）。"""
    if not text or not isinstance(text, str):
        return False
    return redact(text) != text
