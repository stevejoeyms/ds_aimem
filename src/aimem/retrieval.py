"""Evidence-first retrieval; no model, Outlook, or remote requests by default."""
from __future__ import annotations

import math
import re
import sqlite3
import zlib
from itertools import islice

from .email.ingest import OUTLOOK_SOURCE
from .tokenizer import tokenize

MAX_QUERY = 240
MAX_HITS = 50
MIN_SEMANTIC_SCORE = 0.55
_ASCII_WORD = re.compile(r"[a-z0-9_]", re.ASCII | re.I)
_CJK = re.compile(r"[\u3400-\u9fff]")
_TERM = re.compile(r"[A-Za-z0-9]+(?:[_.-][A-Za-z0-9]+)*|[\u3400-\u9fff]+|[^\W\d_]+")
_SPACE = re.compile(r"\s+")


def _literal(text, phrase):
    if not text or not phrase:
        return 0
    text = _SPACE.sub(" ", text).casefold()
    pattern = re.escape(phrase.casefold())
    if _ASCII_WORD.match(phrase[0]):
        pattern = r"(?<![a-z0-9_])" + pattern
    if _ASCII_WORD.match(phrase[-1]):
        pattern += r"(?![a-z0-9_])"
    return int(bool(re.search(pattern, text)))


def _all_terms(text, query):
    terms = _TERM.findall(query)
    return int(len(terms) > 1 and all(_literal(text, t) for t in terms))


def is_outlook(source_type):
    return OUTLOOK_SOURCE in str(source_type or "").casefold().split(":")


def no_outlook_sql(column):
    # Internal callers pass static identifiers, never user input.
    return f"instr(':'||lower(coalesce({column},''))||':', ':email_outlook:')=0"


def no_outlook_memory_sql(alias="m"):
    return (no_outlook_sql(f"{alias}.source_type") + f" AND NOT EXISTS ("
            "SELECT 1 FROM memory_evidence xp JOIN evidence xe USING(evidence_id) "
            f"WHERE xp.memory_id={alias}.memory_id AND NOT ({no_outlook_sql('xe.source_type')}))")


def revocation_filter():
    # A revocation of an Outlook excerpt is conservatively applied to its whole
    # message: otherwise a legacy/v1/adjacent excerpt could disclose it again.
    return (" AND NOT EXISTS (SELECT 1 FROM evidence z "
            "JOIN memory_evidence rz USING(evidence_id) JOIN memory rm USING(memory_id) "
            "WHERE z.source_type=e.source_type AND z.source_id=e.source_id "
            "AND (e.source_type='email_outlook' OR z.evidence_id=e.evidence_id) "
            "AND rm.status IN ('retracted','rejected'))")


def _visibility(conn, source_type, source_id):
    """Filters are shared by literal, FTS, and semantic candidate lookup."""
    sql = " AND e.kind <> 'email_index' AND length(trim(e.excerpt)) > 0"
    params = []
    if source_type == OUTLOOK_SOURCE:
        # Legacy excerpt survives in the ledger for citations; use it in search
        # only when the message has not been upgraded to subject/paragraph rows.
        sql += (" AND (e.kind <> 'email' OR NOT EXISTS (SELECT 1 FROM evidence ix "
                "WHERE ix.source_type=e.source_type AND ix.source_id=e.source_id AND ix.kind='email_index'))")
    else:
        sql += " AND " + no_outlook_sql("e.source_type")
    if source_type:
        sql += " AND e.source_type=?"
        params.append(source_type)
    if source_id:
        sql += " AND e.source_id=?"
        params.append(source_id)
    sql += revocation_filter()
    return sql, params


def dedupe_rows_by_source(rows, limit: int, max_per_source: int = 1):
    """Collapse multiple hits from the same source_id/thread so Top-K stays diverse."""
    lim = max(0, int(limit or 0))
    if not lim or not rows or not max_per_source or max_per_source < 1:
        return list(rows)[:lim] if lim else []
    counts = {}
    primary, overflow = [], []
    for row in rows:
        key = row.get("source_id") or row.get("thread_id") or row.get("evidence_id") or row.get("memory_id")
        seen = counts.get(key, 0)
        if seen < max_per_source:
            counts[key] = seen + 1
            primary.append(row)
        else:
            overflow.append(row)
    if len(primary) >= lim:
        return primary[:lim]
    return (primary + overflow)[:lim]


def search_evidence(conn, query, *, source_type=None, source_id=None, limit=10,
                    semantic=None, diagnostics=None, session_messages_only=False,
                    max_per_source: int | None = None,
                    min_semantic_score: float | None = None):
    """Return literal phrase, then all-term, then optional high-score vector hits.

    semantic(query, source_type=..., source_id=..., limit=...) returns iterable
    (evidence_id, cosine) pairs, never trusted as records. Results are rejoined
    under exactly the same visibility filters. Providers must be local/approved.
    """
    threshold = MIN_SEMANTIC_SCORE
    if min_semantic_score is not None:
        try:
            val = float(min_semantic_score)
            if math.isfinite(val):
                threshold = max(0.0, min(1.0, val))
        except (TypeError, ValueError):
            pass
    q = _SPACE.sub(" ", (query or "").strip())
    if not q or len(q) > MAX_QUERY or not _TERM.search(q):
        return []
    lim = max(0, min(int(limit), MAX_HITS))
    if not lim:
        return []
    fetch_lim = min(MAX_HITS, lim * 4) if max_per_source is not None else lim
    # SQLite refuses to replace a function while another cursor is active.
    try:
        conn.execute("SELECT aimem_literal('', ''), aimem_all_terms('', '')").fetchone()
    except sqlite3.OperationalError as exc:
        if "no such function" not in str(exc):
            raise
        conn.create_function("aimem_literal", 2, _literal, deterministic=True)
        conn.create_function("aimem_all_terms", 2, _all_terms, deterministic=True)
    try:
        conn.execute("SELECT aimem_history_literal(NULL,'')").fetchone()
    except sqlite3.OperationalError as exc:
        if "no such function" not in str(exc):
            raise
        conn.create_function("aimem_history_literal", 2, lambda blob, phrase:
            _literal(zlib.decompress(blob).decode(), phrase) if blob else 0, deterministic=True)
    filters, args = _visibility(conn, source_type, source_id)
    if session_messages_only:
        filters += " AND e.kind='session_message'"
    sort = " ORDER BY e.kind='email_subject' DESC, COALESCE(NULLIF(e.ts,''),e.created_at) DESC, e.evidence_id"
    rows = [dict(r, match="exact", untrusted_source=True) for r in conn.execute(
        "SELECT e.* FROM evidence e WHERE aimem_literal(e.excerpt,?)" + filters + sort + " LIMIT ?",
        [q, *args, fetch_lim])]
    if source_type != OUTLOOK_SOURCE:
        from .retained import enrich
        enrich(conn, rows, q, filters, args, fetch_lim, user_only=session_messages_only)
    seen = {r["evidence_id"] for r in rows}
    if len(rows) < fetch_lim and len(_TERM.findall(q)) > 1:
        # FTS narrows and ranks candidates, but a raw all-term check rejects
        # fragmented abbreviations, stale FTS rows, and tokenization collisions.
        tokens = list(dict.fromkeys(t for t in tokenize(q).split() if _TERM.search(t)))[:20]
        if tokens:
            match = " AND ".join('"' + t.replace('"', '""') + '"' for t in tokens)
            try:
                more = conn.execute(
                    "SELECT e.*, bm25(evidence_fts) AS rank FROM evidence_fts "
                    "JOIN evidence e USING(evidence_id) WHERE evidence_fts MATCH ? "
                    "AND NOT aimem_literal(e.excerpt,?) AND aimem_all_terms(e.excerpt,?)" + filters +
                    " ORDER BY rank, e.evidence_id LIMIT ?", [match, q, q, *args, fetch_lim - len(rows)])
                for r in more:
                    if r["evidence_id"] not in seen:
                        rows.append(dict(r, match="lexical", untrusted_source=True))
                        seen.add(r["evidence_id"])
            except sqlite3.OperationalError as exc:
                if "evidence_fts" not in str(exc) and "fts5" not in str(exc):
                    raise
                if diagnostics is not None:
                    diagnostics["fts_degraded"] = True
    if len(rows) < fetch_lim and semantic is not None:
        scores = {}
        try:
            for eid, score in islice(semantic(q, source_type=source_type, source_id=source_id,
                                               limit=MAX_HITS), MAX_HITS):
                if (isinstance(eid, str) and eid not in seen and isinstance(score, (float, int))
                        and math.isfinite(score) and threshold <= score <= 1.0):
                    scores[eid] = max(score, scores.get(eid, 0))
        except Exception:
            scores.clear()
            if diagnostics is not None:
                diagnostics["semantic_degraded"] = True
        if scores:
            marks = ",".join("?" for _ in scores)
            eligible = {r["evidence_id"]: dict(r) for r in conn.execute(
                "SELECT e.* FROM evidence e WHERE e.evidence_id IN (" + marks + ")" + filters,
                [*scores, *args])}
            # Uppercase identifier tokens are hard anchors even in semantic mode;
            # a synonym for the surrounding words is fine, a different project is not.
            anchors = [t for t in _TERM.findall(q) if re.fullmatch(r"[A-Z][A-Z0-9_.-]+", t)]
            for eid in sorted(eligible, key=lambda k: (-scores[k], k)):
                r = eligible[eid]
                if all(_literal(r["excerpt"], a) for a in anchors):
                    rows.append(dict(r, match="semantic", score=scores[eid], untrusted_source=True))
                    if len(rows) == fetch_lim:
                        break
    if max_per_source is not None:
        return dedupe_rows_by_source(rows, lim, max_per_source=max_per_source)
    return rows


def recall_evidence(conn, query, *, historical_intent=False, **kwargs):
    """Caller supplies historical intent; no collection/automatic model context here."""
    if historical_intent is not True:
        return {"results": [], "abstained": True, "reason": "no_historical_intent"}
    diagnostics = {}
    rows = search_evidence(conn, query, diagnostics=diagnostics, **kwargs)
    return {"results": rows, "abstained": not rows,
            "reason": None if rows else "no_relevant_evidence", **diagnostics}
