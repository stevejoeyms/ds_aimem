"""邮件 -> 候选记忆：evidence + 规则草稿，一律待审（不自动生效）。"""
from __future__ import annotations

from ..candidates import drafts_from_text
from ..ledger import MemoryStore
from ..util import clip
from .backend import EmailFull


def ingest_email(store: MemoryStore, email: EmailFull, *, note=None,
                 confidence_cap: float = 0.8, scope: str = "email",
                 auto: bool = False) -> dict:
    eid = store.add_evidence(
        kind="email", source_type="email_outlook", source_id=email.entry_id,
        locator="", speaker=email.sender, ts=str(email.received),
        excerpt=clip((email.subject or "") + "\n" + (email.body or ""), 600))
    text = (email.subject or "") + "\n" + (email.body or "")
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
            source_id=d["source_id"], evidence_id=eid, note=note)
        added.append({"memory_id": mid, "inserted": inserted, "status": st,
                      "predicate": d["predicate"], "value": clip(d["value"], 80)})
    return {"email_entry_id": email.entry_id, "subject": clip(email.subject, 120),
            "evidence_id": eid, "added": added}
