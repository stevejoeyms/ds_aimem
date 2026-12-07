"""Shared outbound policy for scheduled model extraction (not local indexing)."""


_HARD_DENY = frozenset({"email_outlook", "generic_xlsx"})


def allows(cfg, source: str) -> bool:
    llm = cfg.llm or {}
    if llm.get("enabled") is not True or source in _HARD_DENY:
        return False
    allowed = llm.get("allowed_sources")
    if not isinstance(allowed, (list, tuple)) or source not in allowed:
        return False
    excluded = (llm.get("extract") or {}).get("exclude_sources") or []
    return source not in excluded
