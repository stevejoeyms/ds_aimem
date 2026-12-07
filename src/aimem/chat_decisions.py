"""Read-only, evidence-scoped decision answers for an already authorized caller."""
from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Collection

from .retrieval import is_outlook, no_outlook_sql

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_AUTHORITY = frozenset(("confirm", "withdraw", "replace"))
_MAX_EVENTS = 50


def _result(project, issue, status="not_found", current_value=None, events=()):
    return {
        "project": project, "issue": issue, "status": status, "current_value": current_value,
        "events": list(events),
        "relationship": {"project": project, "issue": issue, "rel": "has_issue",
                         "evidence_ids": [event["evidence_id"] for event in events]} if events else None,
    }


def _projected_state(raw, visible_authority):
    """Accept materialized state only with its full, visible authoritative history."""
    if raw is None:
        return "unresolved", None
    try:
        state = json.loads(raw)
        history = [tuple(event.get(k, "") for k in ("evidence_id", "ts", "action", "value", "target"))
                   for event in state["events"] if event["action"] in _AUTHORITY]
        if history != visible_authority:
            return "unresolved", None
        status = state["status"]
        if status in ("conflict", "unresolved", "withdrawn"):
            return status, None
        if status == "confirmed":
            value = state["current_value"]
            cited = {evidence_id for evidence_id, _, action, v, _ in visible_authority
                     if v == value and action in ("confirm", "replace")}
            alternatives = state["alternatives"]
            if (len(alternatives) == 1 and alternatives[0]["value"] == value
                    and alternatives[0]["evidence_ids"]
                    and set(alternatives[0]["evidence_ids"]) <= cited):
                return status, value
    except (AttributeError, KeyError, TypeError, ValueError):
        pass
    return "unresolved", None


def query_decision(conn, project, issue, *, source_type=None, source_id=None, allowed_sources=None) -> dict:
    """Look up one exact, case-sensitive project/issue and cite a direct has_issue edge.

    The caller must authorize history disclosure first. A trusted allowlist of exact
    source types defaults to DSH; source_type/source_id are exact, narrowing selectors.
    Outlook is always denied. Only visible, non-retracted decision events are cited.
    No lookup through ordinary memories or unrelated graph edges is performed.
    """
    if not all(isinstance(key, str) and _ID.fullmatch(key) for key in (project, issue)):
        return _result(None, None)
    not_found = _result(project, issue)
    if allowed_sources is None:
        allowed_sources = ("dsh",)
    if (isinstance(allowed_sources, (str, bytes)) or not isinstance(allowed_sources, Collection)
            or any(not isinstance(item, str) for item in allowed_sources)):
        return not_found
    allowed = set(item for item in allowed_sources if item and not is_outlook(item))
    if source_type is not None:
        if not isinstance(source_type, str):
            return not_found
        allowed.intersection_update((source_type,))
    if not allowed or (source_id is not None and (not isinstance(source_id, str) or not source_id)):
        return not_found
    marks = ",".join("?" for _ in allowed)
    # One statement gives the evidence, exclusion check, and projection the same
    # SQLite snapshot. A filtered replay could falsely resurrect a confirmed value.
    try:
        rows = conn.execute(f"""
            WITH scoped AS (
                SELECT d.evidence_id, d.ts, d.action, d.value, d.target, e.source_type,
                       d.action NOT IN ('propose','report') OR d.authoritative <> 0 AS state_changing,
                       t.evidence_id IS NULL AND {no_outlook_sql('e.source_type')}
                       AND e.kind = 'session_message' AND length(trim(e.excerpt)) > 0
                       AND e.source_type IN ({marks}) AND (? IS NULL OR e.source_id = ?)
                       AND NOT EXISTS (
                           SELECT 1 FROM memory_evidence me JOIN memory m USING(memory_id)
                           WHERE me.evidence_id=d.evidence_id AND m.status IN ('retracted','rejected')
                       ) AND ((d.action IN ('propose','report') AND d.authoritative = 0)
                              OR (d.action IN ('confirm','withdraw','replace') AND d.authoritative = 1))
                       AS visible
                FROM decision_event d
                LEFT JOIN evidence e USING(evidence_id)
                LEFT JOIN decision_tombstone t USING(evidence_id)
                WHERE d.project=? AND d.issue=?
            ), coverage AS (
                SELECT max(state_changing AND NOT coalesce(visible,0)) AS incomplete
                FROM scoped
            )
            SELECT evidence_id, ts, action, value, target, source_type, incomplete,
                   (SELECT projection FROM decision_issue WHERE project=? AND issue=?)
            FROM scoped CROSS JOIN coverage
            WHERE visible
            ORDER BY ts DESC, evidence_id DESC LIMIT ?
            """, (*sorted(allowed), source_id, source_id, project, issue, project, issue,
                  _MAX_EVENTS + 1)).fetchall()
    except sqlite3.OperationalError as exc:
        if str(exc) in {"no such table: decision_event", "no such table: decision_issue",
                        "no such table: decision_tombstone"}:
            return not_found  # read-only access also works before the sidecar is initialized
        raise
    if not rows:
        return not_found

    incomplete, projection = rows[0][6:8]
    truncated = len(rows) > _MAX_EVENTS
    rows = list(reversed(rows[:_MAX_EVENTS]))
    visible_authority = [tuple(row[:5]) for row in rows if row[2] in _AUTHORITY]
    current_value = None
    if visible_authority and not (incomplete or truncated):
        status, current_value = _projected_state(projection, visible_authority)
    elif visible_authority:
        status = "unresolved"
    else:
        status = "proposed" if any(row[2] == "propose" for row in rows) else "reported"

    # Do not repeat a partial authoritative chain: a visible replacement could
    # otherwise disclose a hidden prior value through its target or appear final.
    events = []
    for eid, ts, action, value, target, origin, *_ in rows:
        if action in _AUTHORITY and (incomplete or truncated):
            continue
        item = {"evidence_id": eid, "source_type": origin, "ts": ts, "action": action,
                "value": value, "untrusted_source": True}
        if target:
            item["target"] = target
        events.append(item)
    return _result(project, issue, status, current_value, events) if events else not_found


def query_decision_with_context(conn, project, issue, *, scoped_dsh_source_id) -> dict:
    """Reference lookup: confirmed projection first, otherwise bounded raw context.

    The already-authorized caller must bind the exact DSH source to the project;
    never infer authority from an excerpt or accept a model-provided source ID.
    Raw context is intentionally not a citation supporting a current decision.
    """
    if not isinstance(scoped_dsh_source_id, str) or not scoped_dsh_source_id:
        return _result(None, None)
    answer = query_decision(conn, project, issue, source_type="dsh", source_id=scoped_dsh_source_id)
    if answer["status"] != "not_found" or answer["project"] is None:
        return answer
    # Match both canonical identifiers as whole anchors, not arbitrary question text.
    anchors = [re.compile(r"(?<![A-Za-z0-9_.-])" + re.escape(key) + r"(?![A-Za-z0-9_.-])")
               for key in (project, issue)]
    if project == issue:
        return answer
    conn.create_function("aimem_decision_anchors", 1, lambda text: int(
        isinstance(text, str) and all(anchor.search(text) for anchor in anchors)), deterministic=True)
    try:
        rows = conn.execute("""
            SELECT e.evidence_id, e.locator, e.ts, substr(e.excerpt, 1, 600)
            FROM evidence e
            WHERE e.source_type='dsh' AND e.source_id=? AND e.kind='session_message'
              AND e.speaker='user' AND aimem_decision_anchors(substr(e.excerpt, 1, 600))
              AND NOT EXISTS (SELECT 1 FROM decision_event d WHERE d.project=? AND d.issue=?)
              AND NOT EXISTS (SELECT 1 FROM decision_event d WHERE d.evidence_id=e.evidence_id)
              AND NOT EXISTS (SELECT 1 FROM decision_tombstone t WHERE t.evidence_id=e.evidence_id)
              AND NOT EXISTS (SELECT 1 FROM memory_evidence me JOIN memory m USING(memory_id)
                              WHERE me.evidence_id=e.evidence_id AND m.status IN ('retracted','rejected'))
            ORDER BY e.ts DESC, e.evidence_id LIMIT 3
            """, (scoped_dsh_source_id, project, issue)).fetchall()
    except sqlite3.OperationalError as exc:
        if str(exc) in {"no such table: decision_event", "no such table: decision_tombstone"}:
            return answer  # Missing revocation metadata is not a reason to disclose raw history.
        raise
    if rows:
        answer["status"] = "unverified_context"
        answer["context"] = [dict(evidence_id=eid, locator=loc, ts=ts, excerpt=text,
                                  untrusted_source=True) for eid, loc, ts, text in rows]
    return answer

