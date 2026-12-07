"""Outlook import: bounded, navigable evidence plus existing rule drafts."""
from __future__ import annotations

import re

from ..candidates import drafts_from_text
from ..ledger import MemoryStore
from ..util import clip, content_hash
from .backend import EmailFull

OUTLOOK_SOURCE = "email_outlook"
BODY_SCAN_CHARS = 8000
CHUNK_CHARS = 500
MAX_PARAGRAPH_CHUNKS = 12
_INDEX = "outlook:index:v1"
_SUBJECT = "outlook:subject:v1"
_BODY = "outlook:body:v1:"
_QUOTE = re.compile(
    r"^(?:[-_ ]{2,}\s*(?:original message|forwarded message|原始邮件|原邮件|转发邮件)\s*[-_ ]*"
    r"|on .+ wrote:|在.+(?:写道|说道)[：:]|begin forwarded message:)$", re.I)
_FROM = re.compile(r"^(?:from|发件人|寄件者)[：:]", re.I)
_MAIL_HEADER = re.compile(r"^(?:sent|date|to|subject|发送时间|收件人|主题)[：:]", re.I)


def current_email_body(body: str) -> str:
    """Bound scanning and remove common quoted/forwarded tails, not a trust signal."""
    lines = (body or "")[:BODY_SCAN_CHARS].splitlines()
    kept = []
    for i, line in enumerate(lines):
        line = line.strip()
        if _QUOTE.match(line) or (_FROM.match(line) and any(
                _MAIL_HEADER.match(s.strip()) for s in lines[i + 1:i + 5])):
            break
        kept.append("" if line.startswith(">") else line)
    return "\n".join(kept)


def _paragraphs(body):
    emitted = 0
    for part, raw in enumerate(re.split(r"\n\s*\n", body), 1):
        remaining = " ".join(raw.split())
        chunk = 0
        while remaining and emitted < MAX_PARAGRAPH_CHUNKS:
            chunk += 1
            split = len(remaining)
            if split > CHUNK_CHARS:
                split = remaining.rfind(" ", CHUNK_CHARS // 2, CHUNK_CHARS + 1)
                if split < 0:
                    split = CHUNK_CHARS
            yield f"{_BODY}{part:04d}:{chunk:04d}", remaining[:split]
            remaining = remaining[split:].lstrip()
            emitted += 1
        if emitted >= MAX_PARAGRAPH_CHUNKS:
            break


def is_email_indexed(store: MemoryStore, entry_id: str) -> bool:
    """A legacy excerpt is not completion; the marker commits with the chunks."""
    return store.conn.execute(
        "SELECT 1 FROM evidence WHERE source_type=? AND source_id=? AND locator=? AND kind='email_index'",
        (OUTLOOK_SOURCE, entry_id, _INDEX)).fetchone() is not None


def _index_email(store, email, subject, body):
    if not is_email_indexed(store, email.entry_id):
        parts = [("email_subject", _SUBJECT, clip(subject, CHUNK_CHARS))] if subject.strip() else []
        parts.extend(("email_paragraph", locator, text) for locator, text in _paragraphs(body))
        for kind, locator, excerpt in parts + [("email_index", _INDEX, "")]:
            store.add_evidence(kind=kind, source_type=OUTLOOK_SOURCE, source_id=email.entry_id,
                               locator=locator, speaker=email.sender, ts=str(email.received),
                               excerpt=excerpt, content_hash=content_hash(excerpt))
    rows = store.conn.execute(
        "SELECT evidence_id,kind FROM evidence WHERE source_type=? AND source_id=? "
        "AND kind IN ('email_subject','email_paragraph') "
        "ORDER BY kind='email_paragraph', locator, evidence_id",
        (OUTLOOK_SOURCE, email.entry_id)).fetchall()
    return ([row[0] for row in rows], [row[0] for row in rows if row[1] == "email_paragraph"])


def ingest_email(store: MemoryStore, email: EmailFull, *, note=None,
                 confidence_cap: float = 0.8, scope: str = "email",
                 auto: bool = False, before_commit=None) -> dict:
    """Write inside the caller's transaction; a failed hook rolls back this email.

    before_commit(evidence_id) must not commit or roll back the shared connection.
    """
    if not email.entry_id or not email.entry_id.strip():
        raise ValueError("Outlook EntryID is required")
    if not store.conn.in_transaction:
        store.conn.execute("BEGIN")
    store.conn.execute("SAVEPOINT outlook_index")
    try:
        result = _ingest(store, email, note, confidence_cap, scope, auto)
        if before_commit is not None:
            before_commit(result["evidence_id"])
    except BaseException:
        store.conn.execute("ROLLBACK TO outlook_index")
        raise
    finally:
        store.conn.execute("RELEASE outlook_index")
    return result


def _ingest(store, email, note, confidence_cap, scope, auto):
    subject = (email.subject or "")[:CHUNK_CHARS]
    body = current_email_body(email.body)
    text = subject + "\n" + body
    evidence_ids, paragraphs = _index_email(store, email, subject, body)
    eid = store.add_evidence(
        kind="email", source_type="email_outlook", source_id=email.entry_id,
        locator="", speaker=email.sender, ts=str(email.received),
        excerpt=clip(text, 600))
    drafts = drafts_from_text(
        text, scope=scope, project=None, source_type="email_outlook",
        source_id=email.entry_id, locator=email.entry_id[:16],
        ts=str(email.received), excerpt=clip(text, 400),
        confidence_cap=confidence_cap)
    if not drafts:
        drafts = [{
            "predicate": "事件",
            "value": clip("%s（%s，%s）" % (email.subject, email.sender, email.received), 300),
            "confidence": 0.55, "scope": scope, "project": None,
            "source_type": "email_outlook", "source_id": email.entry_id,
            "locator": "", "ts": str(email.received), "excerpt": clip(text, 400),
        }]
    added = []
    for d in drafts:
        mid, inserted, st = store.add_memory(
            subject="user", predicate=d["predicate"], value=d["value"],
            scope=d["scope"], project=d["project"],
            status="active" if auto else "candidate",
            confidence=d["confidence"], source_type=d["source_type"],
            source_id=d["source_id"], evidence_id=eid, note=note, commit=False)
        added.append({"memory_id": mid, "inserted": inserted, "status": st,
                      "predicate": d["predicate"], "value": clip(d["value"], 80)})
    return {"email_entry_id": email.entry_id, "subject": clip(email.subject, 120),
            "evidence_id": eid, "evidence_ids": evidence_ids,
            "paragraph_evidence_ids": paragraphs, "added": added}
