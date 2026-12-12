"""离线规则快照来自 ds_privacy 85a504b privacy_guard/rules.py。

升级时从上游同步并运行 test_private_summary，不在此分叉规则。
"""

from ._privacy_rules import Scope
from .util import clip
from .redact import redact


def protected_texts(texts):
    scope = Scope()
    try:
        return [scope.mask(redact(text)) for text in texts]
    finally:
        scope.close()


def extraction_view(cfg, text):
    # 先保护再截断，避免把号码切成规则无法识别的残片。
    return clip(protected_texts([text])[0], int(cfg.llm.get("max_batch_chars") or 6000))


def protected_messages(messages):
    if not all(
        isinstance(m, dict)
        and m.get("role") in ("user", "system", "assistant")
        and isinstance(m.get("content"), str)
        for m in messages
    ):
        raise ValueError("unsupported model message")
    values = protected_texts([m["content"] for m in messages])
    return [{"role": m["role"], "content": v} for m, v in zip(messages, values)]
