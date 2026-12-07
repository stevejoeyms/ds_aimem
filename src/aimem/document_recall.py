"""Explicit project-candidate recall. No general chat or main-library fallback."""
from __future__ import annotations

from collections import Counter
import math
import re
import struct

from .document_once import SOURCE
from .embed import _embed_texts, _local_endpoint
from .util import now_iso

MAX_CANDIDATES = 1000
_TOKENS = re.compile(r'[a-z0-9]+|[㐀-鿿]+')
_GROUP = re.compile(r'[甲乙丙丁戊己庚辛壬癸]组')


def _tokens(text):
    terms = set()
    for part in _TOKENS.findall(text.casefold()):
        if ord(part[0]) < 128:
            if len(part) > 1:
                terms.add(part)
        else:
            terms.update(part[i:i + 2] for i in range(len(part) - 1))
    return terms


def _rows(conn, project):
    if not isinstance(project, str) or not project.strip() or len(project) > 100:
        raise ValueError('Select one explicit project')
    rows = conn.execute('''
        SELECT m.memory_id, e.evidence_id, e.locator, e.excerpt
          FROM memory m JOIN memory_evidence me USING(memory_id)
          JOIN evidence e USING(evidence_id)
         WHERE m.project=? AND m.scope=? AND m.source_type=? AND e.source_type=?
           AND e.source_id=m.source_id AND e.kind='document_excerpt'
           AND m.status='candidate' AND m.predicate='document_note'
           AND m.valid_to IS NULL AND e.excerpt<>''
         ORDER BY m.memory_id, e.evidence_id LIMIT ?
    ''', (project.strip(), f'project:{project.strip()}', SOURCE, SOURCE, MAX_CANDIDATES + 1)).fetchall()
    if len(rows) > MAX_CANDIDATES:
        raise ValueError('Pilot corpus limit reached')
    return rows


def retract(conn, memory_id):
    """Withdraw a document candidate and its optional vector atomically."""
    now = now_iso()
    with conn:
        changed = conn.execute('''UPDATE memory SET status='retracted', valid_to=?, updated_at=?
                                  WHERE memory_id=? AND source_type=? AND predicate='document_note'
                                    AND status='candidate' ''', (now, now, memory_id, SOURCE)).rowcount
        if changed:
            conn.execute('DELETE FROM memory_embedding WHERE memory_id=?', (memory_id,))
    return bool(changed)


def _endpoint(port):
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError('Select a trusted local runtime port')
    return _local_endpoint({'base_url': f'http://127.0.0.1:{port}/v1'})


def _space(endpoint):
    return 'document-candidate:' + endpoint['space']


def index(conn, project, port):
    """Build only the explicit candidate project's vectors via trusted loopback."""
    ep = _endpoint(port)
    snapshot = _rows(conn, project)
    grouped = {}
    for mid, _, _, excerpt in snapshot:
        grouped.setdefault(mid, []).append(excerpt)
    ids = list(grouped)
    packed = []
    for i in range(0, len(ids), 16):
        texts = ['\n'.join(grouped[mid])[:480] for mid in ids[i:i + 16]]
        packed.extend(struct.pack('<512f', *vec) for vec in _embed_texts(ep, texts))
    with conn:
        conn.execute('BEGIN IMMEDIATE')
        if snapshot != _rows(conn, project):
            raise ValueError('Candidate set changed; run indexing again')
        conn.executemany('''INSERT INTO memory_embedding(memory_id, model, dim, vec, updated_at)
                            VALUES (?, ?, 512, ?, ?) ON CONFLICT(memory_id) DO UPDATE
                            SET model=excluded.model, dim=excluded.dim, vec=excluded.vec,
                                updated_at=excluded.updated_at''',
                         [(mid, _space(ep), blob, now_iso()) for mid, blob in zip(ids, packed)])
    return len(ids)


def _cosine(a, b):
    norm = math.sqrt(sum(x*x for x in a) * sum(x*x for x in b))
    return sum(x*y for x, y in zip(a, b)) / norm if norm else 0.0


def search(conn, project, question, *, port=None, minimum=0.65):
    """Retrieve verbatim candidate evidence, not a confirmed answer."""
    if not isinstance(question, str) or not question.strip() or len(question) > 240:
        raise ValueError('Select a question of up to 240 characters')
    if not 0 < minimum <= 1:
        raise ValueError('Invalid similarity cutoff')
    ep = _endpoint(port) if port is not None else None
    anchors = set(_GROUP.findall(question))
    def eligible(row):
        return anchors.issubset(_GROUP.findall(row[3]))

    rows = [row for row in _rows(conn, project) if eligible(row)]
    query = _tokens(question)
    terms = [_tokens(row[3]) for row in rows]
    freq = Counter(t for ts in terms for t in ts)
    keyword = {}
    for row, ts in zip(rows, terms):
        matched = query & ts
        if len(matched) >= 2 or any(t.isascii() and len(t) >= 3 for t in matched):
            keyword[row[1]] = sum(math.log1p(len(rows) / freq[t]) for t in matched)
    semantic = {}
    outcome = 'off'
    if ep and rows:
        ids = {row[0] for row in rows}
        vectors = {mid: struct.unpack('<512f', blob) for mid, blob in conn.execute(
            'SELECT memory_id, vec FROM memory_embedding WHERE model=? AND dim=512 '
            "AND typeof(vec)='blob' AND length(vec)=2048", (_space(ep),)) if mid in ids}
        outcome = 'not-indexed'
        if vectors:
            try:
                qvec = _embed_texts(ep, [question], query=True)[0]
                semantic = {mid: score for mid, vec in vectors.items()
                            if (score := _cosine(vec, qvec)) >= minimum}
                outcome = 'ok'
            except (OSError, ValueError, RuntimeError, TypeError, KeyError):
                outcome = 'unavailable'
    # A second authoritative read excludes candidates changed during the vector request.
    results = []
    ranked = sorted((row for row in _rows(conn, project) if eligible(row)) if ep else rows, key=lambda row: (
        -int(row[1] in keyword), -keyword.get(row[1], 0), -semantic.get(row[0], 0), row[1]))
    for mid, eid, locator, quote in ranked:
        if eid in keyword or mid in semantic:
            results.append({'memory_id': mid, 'locator': locator, 'excerpt': quote,
                            'method': 'keyword' if eid in keyword else 'vector'})
        if len(results) == 3:
            break
    return {'citations': results, 'embedding': outcome}
