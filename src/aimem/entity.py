"""实体归一：alias 表 + 保守规则，全部派生可重建。

- 规则归一（norm）：大小写/分隔符归一后相同 且 谓词相同 的值才自动并；
- 高别名度保护：一个 canonical 的自动别名数达到阈值就停止扩张
  （防“错误合并雪球”，LLM 增量实体归并的已知失败模式）；
- 人工合并走 aimem entity merge（写 rule='manual'，不受阈值限制）。
"""
from __future__ import annotations

import re
import unicodedata

from .util import now_iso

AUTO_MERGE_LIMIT = 8   # 单个 canonical 的自动别名数上限

_INVALID_ENTITY_PREFIX = ("{", "[", '"', "'", "$", "<", "#", "//", "/*")
_JSON_KEY_SYNTAX = re.compile(r'["\']\s*:')
_HAS_WORD_CHAR = re.compile(r"[A-Za-z0-9\u4e00-\u9fff\u3400-\u4dbf]")


def is_valid_entity_name(name: str, *, max_len: int | None = 60) -> bool:
    """Reject JSON fragments, code lines, and empty/oversized strings as KG entity names."""
    s = str(name or "").strip()
    if not s or (max_len is not None and len(s) > max_len):
        return False
    if any(ch in s for ch in ("\r", "\n", "\t")):
        return False
    if s.startswith(_INVALID_ENTITY_PREFIX):
        return False
    if _JSON_KEY_SYNTAX.search(s):
        return False
    if not _HAS_WORD_CHAR.search(s):
        return False
    return True


def norm_key(s) -> str:
    s = str(s or "").strip().lower()
    return "".join(ch for ch in s
                   if ch not in "_-.· 　\t-—–()（）[]【】")


def rebuild_aliases(conn) -> dict:
    """规则归一：norm_key 相同且谓词相同的记忆值 -> alias(canonical)。幂等可重跑。"""
    conn.execute("DELETE FROM entity_alias WHERE rule='norm'")
    rows = conn.execute(
        "SELECT predicate, value, COUNT(*) AS n FROM memory"
        " WHERE status IN ('active','superseded') GROUP BY predicate, value").fetchall()
    groups: dict = {}
    for r in rows:
        k = norm_key(r["value"])
        if len(k) >= 2:
            groups.setdefault((r["predicate"], k), []).append((r["value"], r["n"]))
    now = now_iso()
    merged = 0
    for (_pred, _nk), items in groups.items():
        if len(items) < 2:
            continue
        canonical = sorted(items, key=lambda x: (-x[1], len(x[0])))[0][0]
        for name, _n in items:
            if name == canonical:
                continue
            cur = conn.execute(
                "INSERT OR IGNORE INTO entity_alias(alias, canonical, rule, created_at)"
                " VALUES(?,?,?,?)", (name, canonical, "norm", now))
            merged += cur.rowcount
    # 高别名度保护：撤销超限的自动合并（防雪球）
    for r in conn.execute(
            "SELECT canonical, COUNT(*) AS n FROM entity_alias WHERE rule='norm'"
            " GROUP BY canonical HAVING n > ?", (AUTO_MERGE_LIMIT,)).fetchall():
        conn.execute("DELETE FROM entity_alias WHERE canonical=? AND rule='norm'",
                     (r["canonical"],))
    conn.commit()
    return {"aliases": conn.execute("SELECT COUNT(*) FROM entity_alias").fetchone()[0],
            "note": "norm 自动归并，上限 %s/节点；人工合并用 aimem entity merge" % AUTO_MERGE_LIMIT}


def canonical_map(conn) -> dict:
    return {r["alias"]: r["canonical"]
            for r in conn.execute("SELECT alias, canonical FROM entity_alias")}


def merge(conn, alias: str, canonical: str) -> bool:
    """人工合并（manual 规则，不受自动上限约束）。"""
    cur = conn.execute(
        "INSERT OR REPLACE INTO entity_alias(alias, canonical, rule, created_at)"
        " VALUES(?,?,?,?)", (alias, canonical, "manual", now_iso()))
    conn.commit()
    return bool(cur.rowcount)


def entity_key(name: str) -> str:
    # Unlike legacy memory normalization, punctuation is identity-bearing (C vs C++).
    return " ".join(unicodedata.normalize("NFC", name).casefold().split())


def typed_name(conn, kind: str, name: str) -> tuple[str, str]:
    key = entity_key(name)
    # One-hop explicit mapping; no transitive accidental merge.
    row = conn.execute("SELECT canonical FROM graph_entity_alias WHERE kind=? AND alias_key=?",
                       (kind, key)).fetchone()
    return (row[0], entity_key(row[0])) if row else (name, key)


def set_typed_alias(conn, kind: str, alias: str, canonical: str | None) -> None:
    if kind not in {"person", "project", "tool", "component", "model", "organization", "concept", "method", "package", "dimension", "database", "technology", "other"}:
        raise ValueError("unknown entity kind")
    key = entity_key(alias)
    if not key:
        raise ValueError("empty alias")
    with conn:
        if canonical is None:
            conn.execute("DELETE FROM graph_entity_alias WHERE kind=? AND alias_key=?", (kind, key))
            return
        target = entity_key(canonical)
        if not target or target == key:
            raise ValueError("alias and canonical must differ")
        rows = conn.execute("SELECT alias_key,canonical FROM graph_entity_alias WHERE kind=?", (kind,))
        if any(a == target or entity_key(c) == key for a, c in rows):
            raise ValueError("canonical names cannot also be aliases")
        conn.execute("INSERT OR REPLACE INTO graph_entity_alias VALUES(?,?,?)", (kind, key, canonical))


def stats(conn) -> dict:
    rows = conn.execute(
        "SELECT canonical, COUNT(*) AS n FROM entity_alias GROUP BY canonical"
        " ORDER BY n DESC LIMIT 10").fetchall()
    return {"total": conn.execute("SELECT COUNT(*) FROM entity_alias").fetchone()[0],
            "top": [dict(r) for r in rows]}
