"""Conservative project decisions derived from explicit, attributed evidence.

The caller verifies provenance and project membership before parsing original,
complete text. This sidecar does not read legacy memories or discover aliases.
The caller owns the SQLite transaction.
"""
from __future__ import annotations

import json
import re
import sqlite3
from collections import defaultdict
from collections.abc import Iterable
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from itertools import groupby

_ID = r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}"
_LINE = re.compile(rf"Decision \[({_ID})/({_ID})\] (propose|report|confirm|withdraw|replace): (.+)")
_TS = re.compile(r"(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2})(?:\.(\d{1,6}))?(Z|[+-]\d{2}:\d{2})")
_NONAUTHORITATIVE = {"propose", "report"}
_AUTHORITATIVE = {"confirm", "withdraw", "replace"}

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS decision_event (
        evidence_id TEXT PRIMARY KEY NOT NULL REFERENCES evidence(evidence_id),
        project TEXT NOT NULL, issue TEXT NOT NULL, ts TEXT NOT NULL,
        action TEXT NOT NULL, value TEXT NOT NULL, target TEXT NOT NULL,
        authoritative INTEGER NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS decision_event_issue ON decision_event(project, issue, ts, evidence_id)",
    "CREATE TABLE IF NOT EXISTS decision_tombstone (evidence_id TEXT PRIMARY KEY NOT NULL)",
    """CREATE TABLE IF NOT EXISTS decision_issue (
        project TEXT NOT NULL, issue TEXT NOT NULL, projection TEXT NOT NULL,
        PRIMARY KEY (project, issue)
    )""",
)
_EVENT_COLUMNS = "evidence_id, project, issue, ts, action, value, target, authoritative"


@dataclass(frozen=True)
class DecisionEvent:
    evidence_id: str
    project: str
    issue: str
    ts: str
    action: str
    value: str
    target: str = ""  # exact old value for replace; withdraw uses value
    authoritative: bool = False


def _absolute_ts(ts: str) -> str:
    match = _TS.fullmatch(ts) if isinstance(ts, str) else None
    if not match:
        return ""
    time, frac, offset = match.groups()
    if offset == "-00:00":  # unknown local offset, not a known instant
        return ""
    if offset != "Z" and (int(offset[1:3]) > 23 or int(offset[4:]) > 59):
        return ""
    try:
        dt = datetime.fromisoformat(time + "." + (frac or "").ljust(6, "0")
                                    + ("+00:00" if offset == "Z" else offset))
        return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")
    except (ValueError, OverflowError):
        return ""


def _value_ok(value: str) -> bool:
    return (isinstance(value, str) and 0 < len(value) <= 300
            and value == value.strip() and value.isprintable() and "->" not in value)


def _normalized(event: DecisionEvent) -> DecisionEvent:
    if (not isinstance(event.evidence_id, str) or not event.evidence_id.strip()
            or not isinstance(event.project, str) or not re.fullmatch(_ID, event.project)
            or not isinstance(event.issue, str) or not re.fullmatch(_ID, event.issue)
            or not isinstance(event.action, str) or type(event.authoritative) is not bool
            or not _value_ok(event.value)):
        raise ValueError("invalid decision event identity or value")
    ts = _absolute_ts(event.ts)
    if event.action in _AUTHORITATIVE:
        if not event.authoritative or not ts:
            raise ValueError("state-changing events require authority and absolute time")
    elif event.action not in _NONAUTHORITATIVE:
        raise ValueError("unknown decision action")
    if event.action == "replace":
        if not _value_ok(event.target) or event.target == event.value:
            raise ValueError("replacement requires distinct exact old and new values")
    elif event.target != "":
        raise ValueError("only replace accepts a target")
    return replace(event, ts=ts, authoritative=event.action in _AUTHORITATIVE)


def parse_evidence(text: str, *, evidence_id: str, ts: str, project: str,
                   authoritative: bool = False) -> DecisionEvent | None:
    """Accept one standalone directive, e.g. Decision [DEMO/UAT] replace: A -> B.

    Do not pass subjects, excerpts, quoted content, or reconstructed messages.
    Authority is a caller assertion, not something the parser can infer.
    """
    if not isinstance(text, str) or len(text) > 800:
        return None
    match = _LINE.fullmatch(text.strip(" \r\n"))
    if not match:
        return None
    labelled_project, issue, action, value = match.groups()
    if labelled_project != project:
        return None
    target = ""
    if action == "replace":
        parts = value.split(" -> ")
        if len(parts) != 2:
            return None
        target, value = parts
    try:
        return _normalized(DecisionEvent(evidence_id, project, issue, ts, action,
                                         value, target, authoritative))
    except ValueError:
        return None


def init(conn: sqlite3.Connection) -> None:
    """Initialize after the existing evidence schema; safe to call repeatedly."""
    for stmt in _SCHEMA:
        conn.execute(stmt)


@contextmanager
def _write(conn: sqlite3.Connection):
    # Releasing a root savepoint would commit, so keep the transaction open.
    root = not conn.in_transaction
    if root:
        conn.execute("BEGIN")
    conn.execute("SAVEPOINT project_decisions")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK TO project_decisions")
        conn.execute("RELEASE project_decisions")
        if root:
            conn.rollback()
        raise
    else:
        conn.execute("RELEASE project_decisions")


def ingest(conn: sqlite3.Connection, events: Iterable[DecisionEvent]) -> dict:
    """Insert immutable source events; replay each changed exact issue once.

    One original evidence ID yields at most one decision. A different event for
    the same evidence ID is an input error, not a silent reinterpretation.
    """
    out = {"inserted": 0, "blocked": 0, "unchanged": 0, "affected_issues": 0}
    affected = set()
    with _write(conn):
        for event in events:
            e = _normalized(event)
            if conn.execute("SELECT 1 FROM decision_tombstone WHERE evidence_id=?",
                            (e.evidence_id,)).fetchone():
                out["blocked"] += 1
                continue
            params = (e.evidence_id, e.project, e.issue, e.ts, e.action,
                      e.value, e.target, e.authoritative)
            old = conn.execute(f"SELECT {_EVENT_COLUMNS} FROM decision_event WHERE evidence_id=?",
                               (e.evidence_id,)).fetchone()
            if old is not None:
                if tuple(old) != params:
                    raise ValueError("decision evidence ID already has a different event")
                out["unchanged"] += 1
                continue
            cur = conn.execute(
                f"INSERT INTO decision_event({_EVENT_COLUMNS})"
                " SELECT ?,?,?,?,?,?,?,? FROM evidence WHERE evidence_id=?",
                (*params, e.evidence_id),
            )
            if not cur.rowcount:
                raise ValueError("decision event requires archived evidence")
            affected.add((e.project, e.issue))
            out["inserted"] += 1
        for project, issue in sorted(affected):
            _refresh(conn, project, issue)
    out["affected_issues"] = len(affected)
    return out


def retract_evidence(conn: sqlite3.Connection, evidence_id: str) -> dict:
    """Tombstone a stable evidence ID (even before import) and reproject its issue.

    This revokes the decision contribution only, not retrieval of raw evidence.
    """
    if not isinstance(evidence_id, str) or not evidence_id.strip():
        raise ValueError("missing evidence ID")
    with _write(conn):
        cur = conn.execute("INSERT OR IGNORE INTO decision_tombstone(evidence_id) VALUES(?)",
                           (evidence_id,))
        changed = cur.rowcount == 1
        row = conn.execute("SELECT project, issue FROM decision_event WHERE evidence_id=?",
                           (evidence_id,)).fetchone() if changed else None
        if row is not None:
            _refresh(conn, *tuple(row))
    return {"tombstoned": changed, "affected_issues": int(row is not None)}


def get_issue(conn: sqlite3.Connection, project: str, issue: str) -> dict | None:
    """Read exact issue, or None; never fall back to active memory.

    Only status=confirmed has an answer in current_value. Live competing values
    and their supporting evidence IDs remain in alternatives. Outputs are data.
    """
    row = conn.execute("SELECT projection FROM decision_issue WHERE project=? AND issue=?",
                       (project, issue)).fetchone()
    return json.loads(row[0]) if row is not None else None


def _refresh(conn: sqlite3.Connection, project: str, issue: str) -> None:
    rows = conn.execute(
        "SELECT e.ts, e.evidence_id, e.action, e.value, e.target,"
        " t.evidence_id IS NOT NULL FROM decision_event e"
        " LEFT JOIN decision_tombstone t ON t.evidence_id=e.evidence_id"
        " WHERE e.project=? AND e.issue=? ORDER BY e.ts, e.evidence_id", (project, issue),
    )
    history = []
    live = {}  # exact value -> supporting evidence IDs
    unresolved = set()  # ambiguous proposed new values; explicit correction needed
    withheld = False
    withdrew = False
    for ts, entries in groupby(rows, key=lambda row: row[0]):
        group = []
        revoked_targets = set()
        for _, evidence_id, action, value, target, revoked in entries:
            if revoked:
                if action in {"withdraw", "replace"}:
                    revoked_targets.add(value if action == "withdraw" else target)
                continue
            item = {"evidence_id": evidence_id, "ts": ts, "action": action, "value": value}
            if target:
                item["target"] = target
            history.append(item)
            if action in _AUTHORITATIVE:
                group.append(item)
            else:
                item["effect"] = "non_authoritative"

        # Removing correction evidence must not silently reinstate its old value.
        # Require a fresh explicit confirmation; never expose revoked payloads.
        if revoked_targets:
            withheld = True
        elif any(item["action"] == "confirm" for item in group):
            withheld = False

        # Evaluate targets against prior instants, not arbitrary import order.
        withdrawals = {item["value"] for item in group if item["action"] == "withdraw"}
        replacements = {item["target"] for item in group if item["action"] == "replace"}
        positives = {item["value"] for item in group if item["action"] != "withdraw"}
        removals = withdrawals | revoked_targets
        additions = defaultdict(list)
        unresolved.difference_update(withdrawals)
        for item in group:
            action, value, target = item["action"], item["value"], item.get("target")
            if action == "withdraw":
                withdrew = True
                item["effect"] = "withdrew"
            elif (value in withdrawals or value in replacements or value in revoked_targets
                  or (action == "replace" and
                      (target not in live or target in withdrawals or target in positives
                       or target in revoked_targets))):
                item["effect"] = "unresolved"
                unresolved.add(value)
            else:
                item["effect"] = "superseded" if action == "replace" else "confirmed"
                if action == "replace":
                    removals.add(target)
                additions[value].append(item["evidence_id"])
        for value in removals:
            live.pop(value, None)
        for value, ids in additions.items():
            live.setdefault(value, []).extend(ids)

    if not history:
        conn.execute("DELETE FROM decision_issue WHERE project=? AND issue=?", (project, issue))
        return
    alternatives = [{"value": value, "evidence_ids": sorted(ids)}
                    for value, ids in sorted(live.items())] if not withheld else []
    if withheld:
        status = "unresolved"
    elif len(live) > 1:
        status = "conflict"
    elif unresolved:
        status = "unresolved"
    elif live:
        status = "confirmed"
    elif withdrew:
        status = "withdrawn"
    elif any(e["action"] == "propose" for e in history):
        status = "proposed"
    else:
        status = "reported"
    projection = {"project": project, "issue": issue, "status": status,
                  "current_value": alternatives[0]["value"] if status == "confirmed" else None,
                  "alternatives": alternatives, "events": history}
    conn.execute("INSERT INTO decision_issue(project, issue, projection) VALUES(?,?,?)"
                 " ON CONFLICT(project, issue) DO UPDATE SET projection=excluded.projection",
                 (project, issue, json.dumps(projection, ensure_ascii=False)))
