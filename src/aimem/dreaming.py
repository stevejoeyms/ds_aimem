"""Incremental, local projection of explicit owner preferences (no model calls).

A trusted host must authenticate the original owner turn out of band. DSH's
logged role/source by themselves do not establish ownership; never pass a flag
supplied by chat text, the model, or an unverified session-log importer.
This sidecar does not configure, inject or expose preferences to a model.
"""
from __future__ import annotations

import re
import sqlite3
from types import MappingProxyType

from .decisions import _absolute_ts
from .util import content_hash

FIELDS = MappingProxyType({
    "language": frozenset({"zh-CN", "en"}),
    "verbosity": frozenset({"concise", "balanced", "detailed"}),
    "answer_order": frozenset({"conclusion-first", "reasoning-first"}),
})
_COMMAND = re.compile(r"Preference \[([a-z_]+)\]: ([A-Za-z-]+)")


def init(conn: sqlite3.Connection) -> None:
    """Prepare the sidecar. Like ingest/revoke, does not commit caller work."""
    conn.execute("""CREATE TABLE IF NOT EXISTS dreaming_preference_event (
        evidence_id TEXT PRIMARY KEY NOT NULL,
        field TEXT NOT NULL,
        value TEXT NOT NULL,
        ts TEXT NOT NULL
    )""")
    # No cascading FK: pruning evidence must not resurrect superseded defaults.
    conn.execute("CREATE INDEX IF NOT EXISTS dreaming_preference_latest "
                 "ON dreaming_preference_event(field, ts DESC, evidence_id)")
    conn.execute("CREATE TABLE IF NOT EXISTS dreaming_preference_tombstone "
                 "(evidence_id TEXT PRIMARY KEY NOT NULL)")


def _identity(value):
    return isinstance(value, str) and 0 < len(value) <= 128 and value.strip() == value


def ingest(conn: sqlite3.Connection, evidence_id: str, *, text: str,
           source_type: str, role: str, trusted_owner: bool = False) -> bool:
    """Project one authenticated original event; duplicate and denied inputs are no-ops.

    Pass the entire original plaintext turn, not a block, excerpt or summary.
    Only a whole-turn Preference command is accepted; ordinary prose and one-off requests
    are ignored. An explicit unset value clears a field without reviving older defaults.
    """
    if (trusted_owner is not True or source_type != "dsh" or role != "user"
            or not _identity(evidence_id) or not isinstance(text, str) or len(text) > 64):
        return False
    match = _COMMAND.fullmatch(text)
    if not match:
        return False
    field, value = match.groups()
    if field not in FIELDS or (value != "unset" and value not in FIELDS[field]):
        return False
    expected = content_hash(text)
    row = conn.execute("SELECT ts FROM evidence WHERE evidence_id=? AND kind='session_message' "
                       "AND source_type='dsh' AND speaker='user' AND excerpt=? AND content_hash=? "
                       "AND length(trim(source_id))>0 AND length(trim(locator))>0",
                       (evidence_id, text, expected)).fetchone()
    ts = _absolute_ts(row[0]) if row else ""
    if not ts:
        return False
    cur = conn.execute("""INSERT INTO dreaming_preference_event(evidence_id,field,value,ts)
        SELECT ?,?,?,? WHERE NOT EXISTS (
            SELECT 1 FROM dreaming_preference_tombstone WHERE evidence_id=?
        ) ON CONFLICT(evidence_id) DO NOTHING""", (evidence_id, field, value, ts, evidence_id))
    return cur.rowcount == 1


def revoke(conn: sqlite3.Connection, evidence_id: str) -> bool:
    """Tombstone an ID in this database, even before import. Caller authorizes the action.

    The source text remains in the evidence ledger. To retain this guarantee on
    restore, retain this table along with the event table; no external journal is
    installed by this module.
    """
    if not _identity(evidence_id):
        return False
    cur = conn.execute("INSERT INTO dreaming_preference_tombstone(evidence_id) VALUES (?) "
                       "ON CONFLICT(evidence_id) DO NOTHING", (evidence_id,))
    return cur.rowcount == 1


def revoke_durably(cfg, conn: sqlite3.Connection, evidence_id: str) -> bool:
    """Journal a local authorized revocation before committing its SQLite effect."""
    if not _identity(evidence_id):
        return False
    from .backup import record_preference_revocation
    record_preference_revocation(cfg, evidence_id)
    with conn:
        init(conn)
        return revoke(conn, evidence_id)


def snapshot(conn: sqlite3.Connection) -> dict:
    """Return fixed values with up to three IDs each, no prose, paths, or archives.

    One indexed lookup per field selects the newest effective timestamp. A tie
    across values abstains rather than guessing. Revocation or loss of the only
    support at the latest timestamp must never bring back an older preference.
    """
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                        "AND name='dreaming_preference_event'").fetchone():
        return {}
    rows = conn.execute("""WITH fields(field) AS (VALUES ('language'),('verbosity'),('answer_order')),
        latest AS (
            SELECT f.field, (SELECT max(p.ts) FROM dreaming_preference_event p WHERE p.field=f.field) AS ts
            FROM fields f
        )
        SELECT p.field,p.value,p.ts,p.evidence_id,e.ts,e.excerpt,e.content_hash,
               t.evidence_id IS NOT NULL OR EXISTS (
                   SELECT 1 FROM memory_evidence me JOIN memory m USING(memory_id)
                   WHERE me.evidence_id=p.evidence_id AND m.status IN ('retracted','rejected')
               ) AS hidden
        FROM latest l JOIN dreaming_preference_event p USING(field,ts)
        LEFT JOIN evidence e ON p.evidence_id=e.evidence_id AND e.kind='session_message'
          AND e.source_type='dsh' AND e.speaker='user' AND length(trim(e.source_id))>0
          AND length(trim(e.locator))>0
        LEFT JOIN dreaming_preference_tombstone t ON p.evidence_id=t.evidence_id
        ORDER BY p.field,p.evidence_id""")
    values = {}
    conflicts = set()
    for field, value, ts, eid, evidence_ts, excerpt, digest, hidden in rows:
        out = values.setdefault(field, {"value": value, "evidence_ids": []})
        if out["value"] != value:
            conflicts.add(field)
        command = f"Preference [{field}]: {value}"
        if (not hidden and len(out["evidence_ids"]) < 3 and excerpt == command
                and digest == content_hash(command) and _absolute_ts(evidence_ts) == ts):
            out["evidence_ids"].append(eid)
    return {field: out for field, out in values.items()
            if field not in conflicts and out["value"] in FIELDS[field] and out["evidence_ids"]}
