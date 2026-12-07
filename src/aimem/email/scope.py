"""Exact account-qualified paths for Outlook plugin intake."""


def exact_folder_path(value):
    if not isinstance(value, str) or len(value) > 1024 or any(
            ch in value for ch in "\\*?") or not value.isprintable():
        return False
    parts = value.split("/")
    return len(parts) >= 2 and all(p and p == p.strip() and p not in (".", "..") for p in parts)


def valid_folder_identity(value):
    return (isinstance(value, (tuple, list)) and len(value) == 2
            and all(isinstance(part, str) and part.strip() and len(part) <= 4096 for part in value))
