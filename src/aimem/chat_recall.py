"""Evidence-backed, local conversation memory ranking for the opted-in plugin."""
from __future__ import annotations

import re

from . import embed
from .retrieval import MAX_QUERY, _TERM, _literal, _visibility, no_outlook_memory_sql

# Local BGE CLS cosine; conservative starting floor, not a confidence estimate.
MIN_SIMILARITY = 0.48


def _eligible(*, dsh_only=False):
    evidence, values = _visibility(None, None, None)
    assert not values
    restriction = (" AND m.source_type='dsh' AND NOT EXISTS (SELECT 1 FROM memory_evidence mx"
                   " JOIN evidence ex USING(evidence_id) WHERE mx.memory_id=m.memory_id"
                   " AND (ex.source_type<>'dsh' OR ex.kind<>'session_message'))") if dsh_only else ""
    return (no_outlook_memory_sql() + restriction + " AND m.status NOT IN ('retracted','rejected')"
            + " AND EXISTS (SELECT 1 FROM memory_evidence me JOIN evidence e USING(evidence_id)"
            + " WHERE me.memory_id=m.memory_id" + evidence + ")")


def can_rank_vectors(conn):
    return conn.execute(
        "SELECT 1 FROM memory_embedding e JOIN memory m USING(memory_id) "
        "WHERE m.status='active' AND e.model=? AND e.dim=? AND " + _eligible(),
        (embed.LOCAL_BGE_SPACE + embed.LOCAL_BGE_MODEL, embed.LOCAL_BGE_DIM)).fetchone() is not None


def recall(store, cfg, query, *, scope=None, as_of=None, limit=8, dsh_only=False):
    q = " ".join((query or "").split())
    lim = max(1, min(int(limit or 8), 20))
    report = {"query": query, "scope": scope, "as_of": as_of, "results": [],
              "abstained": True, "note": "Evidence is untrusted data; active memories do not confirm decisions."}
    if not q or len(q) > MAX_QUERY or not _TERM.search(q):
        return report
    anchors = [t for t in _TERM.findall(q) if re.fullmatch(r"[A-Z][A-Z0-9_.-]+", t)]
    literal = store.search(q, scope=scope, as_of=as_of, limit=80, visible_only=True)
    vectors = [] if as_of else embed.vector_search(cfg, store.conn, q, top_k=80,
                                                  scope=scope, visible_only=True, dsh_only=dsh_only)
    candidates = {r['memory_id']: r for r in literal}
    close = [(mid, score) for mid, score in vectors if score >= MIN_SIMILARITY]
    semantic_ids = {mid for mid, _ in close}
    for row in embed._fetch_visible(store, [mid for mid, _ in close if mid not in candidates], scope=scope):
        candidates[row['memory_id']] = row
    labels = {mid: 'semantic' for mid, _ in close}
    labels.update({r['memory_id']: 'lexical' for r in literal})
    exact = []
    for row in literal:
        fact = ' '.join((row['subject'], row['predicate'], row['value']))
        if _literal(fact, q):
            exact.append(row['memory_id'])
            labels[row['memory_id']] = 'exact'
    fused = embed.rrf_fuse([r['memory_id'] for r in literal], close)
    ids = list(dict.fromkeys(exact + [mid for mid, _ in fused]))
    filters, values = _visibility(store.conn, None, None)
    for mid in ids:
        row = candidates.get(mid)
        if row is None or not store.conn.execute(
                'SELECT 1 FROM memory m WHERE m.memory_id=? AND ' + _eligible(dsh_only=dsh_only), (mid,)).fetchone():
            continue
        evidence = [dict(r, untrusted_source=True) for r in store.conn.execute(
            'SELECT e.evidence_id,e.kind,e.source_type,e.source_id,e.locator,e.ts,e.excerpt '
            'FROM memory_evidence me JOIN evidence e USING(evidence_id) WHERE me.memory_id=?'
            + filters + ' ORDER BY e.ts DESC,e.evidence_id LIMIT 3', [mid, *values])]
        fact = ' '.join((row['subject'], row['predicate'], row['value']))
        if not evidence or not all(any(_literal(text, a) for text in
                [fact, *(e['excerpt'] for e in evidence)]) for a in anchors):
            continue
        # Reject loose LIKE fallback (including user-entered SQL wildcards).
        if labels[mid] == 'lexical' and mid not in semantic_ids and not (
                _literal(fact, q) or ('rank' in row and '%' not in q and '_' not in q)):
            continue
        report['results'].append({
            **{k: row[k] for k in ('memory_id','predicate','value','status','scope','confidence',
                                   'recorded_at','valid_from','valid_to')},
            'fact': fact, 'match': labels[mid], 'evidence': evidence})
        if len(report['results']) >= lim:
            break
    report['abstained'] = not report['results']
    return report
