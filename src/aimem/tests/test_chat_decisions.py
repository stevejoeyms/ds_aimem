"""Decision answers over disposable, synthetic evidence only."""
import json
import sqlite3
import unittest

from aimem import decisions
from aimem.chat_decisions import query_decision, query_decision_with_context
from aimem.db import init_db


class ChatDecisionTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        init_db(self.conn)
        decisions.init(self.conn)

    def event(self, eid, action, value, *, project="CAC", issue="UAT", day=1,
              source_type="dsh", source_id="session-1", kind="session_message", target=""):
        ts = f"2026-04-{day:02d}T10:00:00+08:00"
        text = f"Decision [{project}/{issue}] {action}: {value}"
        self.conn.execute("INSERT INTO evidence(evidence_id,kind,source_type,source_id,ts,excerpt)"
                          " VALUES(?,?,?,?,?,?)", (eid, kind, source_type, source_id, ts, text))
        decisions.ingest(self.conn, [decisions.DecisionEvent(
            eid, project, issue, ts, action, value, target, action in ("confirm", "withdraw", "replace"))])

    def memory(self, mid, value, status, evidence_id=None):
        self.conn.execute("INSERT INTO memory(memory_id,predicate,value,status,source_type,recorded_at)"
                          " VALUES(?, 'date', ?, ?, 'dsh', '2026-04-01')", (mid, value, status))
        if evidence_id:
            self.conn.execute("INSERT INTO memory_evidence VALUES(?,?)", (mid, evidence_id))

    def lookup(self, **filters):
        return query_decision(self.conn, "CAC", "UAT", **filters)

    def test_direct_relationship_only_cites_exact_project_issue(self):
        self.event("target", "propose", "April 12")
        self.event("other-project", "confirm", "April 15", project="OTHER")
        self.event("other-issue", "confirm", "April 17", issue="SIT")
        answer = self.lookup()
        self.assertEqual(answer["status"], "proposed")
        self.assertIsNone(answer["current_value"])
        self.assertEqual(answer["relationship"], {"project": "CAC", "issue": "UAT", "rel": "has_issue",
                                                    "evidence_ids": ["target"]})
        self.assertEqual([event["evidence_id"] for event in answer["events"]], ["target"])
        self.assertTrue(answer["events"][0]["untrusted_source"])
        self.assertNotIn("excerpt", answer["events"][0])
        self.assertEqual(query_decision(self.conn, "cac", "UAT")["status"], "not_found")

    def test_outlook_is_never_cited_even_if_requested_or_allowlisted(self):
        before = self.lookup()
        self.event("hidden-confirm", "confirm", "private deadline", source_type="email_outlook",
                   kind="email")
        self.event("wrapped-email", "report", "wrapped private text", source_type="mcp:EMAIL_OUTLOOK")
        self.assertEqual(self.lookup(), before)
        for source in ("email_outlook", "mcp:EMAIL_OUTLOOK"):
            self.assertEqual(self.lookup(source_type=source, allowed_sources={source}), before)
        self.event("visible", "report", "reported date", day=2)
        answer = self.lookup(allowed_sources={"dsh", "email_outlook", "mcp:EMAIL_OUTLOOK"})
        self.assertEqual(answer["status"], "reported")
        self.assertIsNone(answer["current_value"])
        self.assertEqual(answer["relationship"]["evidence_ids"], ["visible"])
        self.assertNotIn("private", json.dumps(answer))

    def test_sources_and_session_selectors_only_narrow(self):
        self.event("own", "propose", "owner draft")
        self.event("another-session", "report", "other session", source_id="session-2")
        self.event("another-source", "propose", "other source", source_type="codex")
        expected = ["own"]
        self.assertEqual(self.lookup(source_type="dsh", source_id="session-1")["relationship"]["evidence_ids"], expected)
        for filters in ({"source_type": "codex"}, {"source_type": ""}, {"source_id": ""},
                        {"source_id": "unknown"}, {"allowed_sources": set()}, {"allowed_sources": "dsh"}):
            self.assertEqual(self.lookup(**filters)["status"], "not_found", filters)
        self.assertEqual(self.lookup(allowed_sources={"codex"}, source_type="codex")["relationship"]["evidence_ids"],
                         ["another-source"])
        self.assertNotIn("other source", json.dumps(self.lookup(source_id="session-1")))

    def test_hidden_or_revoked_evidence_has_no_relationship_or_fallback(self):
        before = self.lookup()
        self.event("tombstone", "propose", "revoked proposal")
        self.event("retracted", "report", "retracted report")
        self.event("rejected", "report", "rejected report")
        self.event("hidden-kind", "report", "non-chat text", kind="email_paragraph")
        decisions.retract_evidence(self.conn, "tombstone")
        self.memory("r", "retr", "retracted", "retracted")
        self.memory("j", "rej", "rejected", "rejected")
        self.memory("legacy", "This was definitely confirmed", "active")
        self.assertEqual(self.lookup(), before)

    def test_visible_complete_authority_and_replacement(self):
        self.event("draft", "propose", "draft value")
        self.event("confirmed", "confirm", "old date", day=2)
        self.event("replacement", "replace", "new date", day=3, target="old date")
        answer = self.lookup()
        self.assertEqual(answer["status"], "confirmed")
        self.assertEqual(answer["current_value"], "new date")
        self.assertEqual(answer["relationship"]["evidence_ids"], ["draft", "confirmed", "replacement"])
        decisions.retract_evidence(self.conn, "replacement")
        answer = self.lookup()
        self.assertNotEqual(answer["status"], "confirmed")
        self.assertIsNone(answer["current_value"])
        self.assertNotIn("new date", json.dumps(answer))
        self.assertNotIn("replacement", json.dumps(answer))

    def test_replacement_with_hidden_dependency_does_not_disclose_target(self):
        self.event("hidden-confirm", "confirm", "private old date", source_id="session-2")
        self.event("visible-replacement", "replace", "new date", day=2, target="private old date")
        self.event("visible-draft", "propose", "sample", day=3)
        answer = self.lookup(source_id="session-1")
        self.assertIsNone(answer["current_value"])
        self.assertNotIn("private old date", json.dumps(answer))
        self.assertNotIn("visible-replacement", json.dumps(answer))
        self.assertEqual(answer["relationship"]["evidence_ids"], ["visible-draft"])

    def test_hidden_correction_cannot_resurrect_old_confirmation(self):
        self.event("old", "confirm", "old date")
        self.event("new", "replace", "new date", day=2, source_type="email_outlook",
                   kind="email", target="old date")
        answer = self.lookup()
        self.assertIsNone(answer["current_value"])
        self.assertNotIn("new date", json.dumps(answer))
        self.assertNotEqual(answer["status"], "confirmed")
        self.assertIsNone(answer["relationship"])

    def test_stale_projection_and_conflict_do_not_confirm(self):
        self.event("one", "confirm", "first")
        self.event("two", "confirm", "second", day=2)
        self.assertEqual(self.lookup()["status"], "conflict")
        self.conn.execute("UPDATE decision_event SET value='mutated' WHERE evidence_id='two'")
        self.assertEqual(self.lookup()["status"], "unresolved")
        self.assertIsNone(self.lookup()["current_value"])

    def test_raw_context_is_scoped_unverified_and_excludes_revoked(self):
        for eid, source, speaker, text in (
            ("visible", "session-1", "user", "CAC UAT 听说周一上线"),
            ("wrong-scope", "session-2", "user", "CAC UAT other session"),
            ("wrong-anchor", "session-1", "user", "CAC UAT-beta adjacent issue"),
            ("assistant", "session-1", "assistant", "CAC UAT not a user message"),
            ("tombstone", "session-1", "user", "CAC UAT revoked"),
            ("rejected", "session-1", "user", "CAC UAT rejected"),
        ):
            self.conn.execute("INSERT INTO evidence(evidence_id,kind,source_type,source_id,speaker,excerpt) "
                              "VALUES(?, 'session_message','dsh',?,?,?)", (eid, source, speaker, text))
        decisions.retract_evidence(self.conn, "tombstone")
        self.memory("j", "rej", "rejected", "rejected")
        self.conn.execute("PRAGMA query_only=ON")
        answer = query_decision_with_context(self.conn, "CAC", "UAT", scoped_dsh_source_id="session-1")
        self.assertEqual(answer["status"], "unverified_context")
        self.assertIsNone(answer["current_value"])
        self.assertIsNone(answer["relationship"])
        self.assertEqual([item["evidence_id"] for item in answer["context"]], ["visible"])
        self.assertTrue(answer["context"][0]["untrusted_source"])
        self.assertNotIn("source_id", answer["context"][0])
        self.assertEqual(query_decision_with_context(self.conn, "CAC", "UAT", scoped_dsh_source_id=None)
                         ["status"], "not_found")

    def test_no_fallback_around_hidden_authoritative_history(self):
        self.event("old", "confirm", "old date")
        self.event("hidden", "replace", "secret", day=2, source_id="elsewhere", target="old date")
        answer = query_decision_with_context(self.conn, "CAC", "UAT", scoped_dsh_source_id="session-1")
        self.assertEqual(answer["status"], "not_found")
        self.assertNotIn("context", answer)

    def test_legacy_database_not_initialized_and_query_only(self):
        self.event("read-only", "propose", "sample")
        self.conn.execute("PRAGMA query_only=ON")
        self.assertEqual(self.lookup()["status"], "proposed")
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        init_db(db)
        db.execute("PRAGMA query_only=ON")
        self.assertEqual(query_decision(db, "CAC", "UAT")["status"], "not_found")
        self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='decision_event'").fetchone())
