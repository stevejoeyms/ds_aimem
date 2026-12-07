"""Versioned, disposable local Dreaming projection of explicit archive relations."""
import json

from .relations import _CHAT_SOURCES, evidence_relations

RULE_VERSION = 1  # Bump when relation grammars or eligible sources change.
BATCH_SIZE = 2000
_SLOTS = ','.join('?' for _ in _CHAT_SOURCES)
_ELIGIBLE = f"e.kind='session_message' AND e.speaker='user' AND e.source_type IN ({_SLOTS})"


def _ensure(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS relation_projection(
        evidence_id TEXT PRIMARY KEY REFERENCES evidence(evidence_id) ON DELETE CASCADE,
        version INTEGER NOT NULL, business INTEGER NOT NULL, edges TEXT NOT NULL)""")
    for event in ('DELETE', 'UPDATE'):
        conn.execute(f"""CREATE TRIGGER IF NOT EXISTS relation_projection_{event.lower()}
            AFTER {event} ON evidence BEGIN
                DELETE FROM relation_projection WHERE evidence_id=OLD.evidence_id;
            END""")


def refresh(conn, *, business_relations, limit=BATCH_SIZE):
    """Commit a bounded batch including no-match rows; rescan after rules change."""
    if not 1 <= limit <= BATCH_SIZE:
        raise ValueError('Invalid relation projection batch size')
    business = int(bool(business_relations))
    with conn:
        _ensure(conn)
        rows = conn.execute(f"""SELECT e.evidence_id, e.excerpt FROM evidence e
            LEFT JOIN relation_projection p ON p.evidence_id=e.evidence_id
                AND p.version=? AND p.business=?
            WHERE {_ELIGIBLE} AND p.evidence_id IS NULL ORDER BY e.rowid LIMIT ?""",
            (RULE_VERSION, business, *_CHAT_SOURCES, limit + 1)).fetchall()
        edges = 0
        for eid, excerpt in rows[:limit]:
            found = list(evidence_relations(eid, excerpt, business_relations=bool(business)))
            conn.execute('INSERT OR REPLACE INTO relation_projection VALUES(?,?,?,?)',
                         (eid, RULE_VERSION, business, json.dumps(found, ensure_ascii=False)))
            edges += len(found)
    pending = len(rows) > limit
    return {'status': 'partial' if pending else 'ok', 'processed': min(len(rows), limit),
            'edges_projected': edges, 'pending': pending}


def iter_current(conn, *, business_relations):
    """Never publish outdated rules or relations unsupported by live evidence."""
    for (encoded,) in conn.execute(f"""SELECT p.edges FROM relation_projection p
            JOIN evidence e ON e.evidence_id=p.evidence_id
            WHERE p.version=? AND p.business=? AND {_ELIGIBLE} AND p.edges<>'[]'
            ORDER BY p.evidence_id""", (RULE_VERSION, int(bool(business_relations)), *_CHAT_SOURCES)):
        yield from json.loads(encoded)
