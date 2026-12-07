"""检索分词：FTS5 的 unicode61 按空格切词，因此中文必须先分词再入索引。

策略：优先 jieba（lcut_for_search，检索粒度）；无 jieba 时退化到零依赖的
CJK 双字段(bigram)切分 —— 两字中文查询（如"北京"）在大词模型下可命中。
写入与查询必须使用同一分词器。
"""
from __future__ import annotations

import re
import warnings

warnings.filterwarnings("ignore", category=SyntaxWarning, message=r"invalid escape sequence")

try:
    import jieba

    jieba.setLogLevel(60)
    _HAS_JIEBA = True
except Exception:  # ImportError 或其它加载失败
    jieba = None
    _HAS_JIEBA = False

_CJK = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]+")
_ASCII = re.compile(r"[A-Za-z0-9_+#.\-]+")


def _bigram_tokens(text: str) -> list[str]:
    out: list[str] = []
    for m in _CJK.finditer(text):
        run = m.group(0)
        if len(run) == 1:
            out.append(run)
        else:
            out.extend(run[i : i + 2] for i in range(len(run) - 1))
    for m in _ASCII.finditer(text):
        out.append(m.group(0).lower())
    return out


def tokenize(text: str) -> str:
    """返回空格分隔的 token 串，供 FTS5 写入与查询共用。"""
    if not text:
        return ""
    text = str(text)
    if _HAS_JIEBA:
        return " ".join(jieba.lcut_for_search(text))
    return " ".join(_bigram_tokens(text))


def backend_name() -> str:
    return "jieba" if _HAS_JIEBA else "bigram"
