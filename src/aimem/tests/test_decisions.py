"""Replay conservative decisions using synthetic original evidence only."""
import sqlite3
import unittest
from dataclasses import replace

from aimem import decisions
from aimem.db import init_db
from aimem.ledger import MemoryStore
from aimem.util import content_hash


class DecisionProjectionTest(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.row_factory = sqlite3.Row
        init_db(self.conn)
        self.conn.execute("PRAGMA foreign_keys=ON")
        decisions.init(self.conn)
        self.store = MemoryStore(self.conn)

    def event(self, locator, directive, *, day=1, project="DEMO", issue="UAT",
              ts=None, authoritative=True):
        ts = ts if ts is not None else f"2026-04-{day:02}T09:00:00+08:00"
        text = f"Decision [{project}/{issue}] {directive}"
        eid = self.store.add_evidence(
            kind="email" if authoritative else "session_message",
            source_type="email_outlook" if authoritative else "dsh",
            source_id="synthetic", locator=locator, ts=ts, excerpt=text,
            content_hash=content_hash(text),
        )
        event = decisions.parse_evidence(text, evidence_id=eid, ts=ts,
                                         project=project, authoritative=authoritative)
        self.assertIsNotNone(event)
        return event

    def get(self, project="DEMO", issue="UAT"):
        return decisions.get_issue(self.conn, project, issue)

    def assert_state(self, status, current=None):
        row = self.get()
        self.assertEqual((row["status"], row["current_value"]), (status, current))
        return row

    def test_legacy_active_is_never_confirmation(self):
        self.store.add_memory(predicate="决策", project="DEMO", value="April 12",
                              scope="DEMO", status="active", source_type="dsh")
        self.assertIsNone(self.get())
        proposed = self.event("chat", "propose: April 12", authoritative=False, ts="")
        decisions.ingest(self.conn, [proposed])
        self.assert_state("proposed")
        self.assertIsNone(self.get("DEMO", "SIT"))

    def test_propose_confirm_reschedule_and_replay(self):
        proposed = self.event("chat", "propose: April 12", authoritative=False)
        confirmed = self.event("mail-1", "confirm: April 12", day=2)
        changed = self.event("mail-2", "replace: April 12 -> April 19", day=3)
        decisions.ingest(self.conn, [proposed])
        self.assert_state("proposed")
        decisions.ingest(self.conn, [confirmed])
        self.assert_state("confirmed", "April 12")
        decisions.ingest(self.conn, [changed])
        after = self.assert_state("confirmed", "April 19")
        self.assertEqual(after["alternatives"], [
            {"value": "April 19", "evidence_ids": [changed.evidence_id]},
        ])
        self.assertEqual([e["effect"] for e in after["events"]],
                         ["non_authoritative", "confirmed", "superseded"])
        self.assertEqual(after["events"][-1]["target"], "April 12")
        self.assertEqual(decisions.ingest(self.conn, [changed, confirmed, proposed]),
                         {"inserted": 0, "blocked": 0, "unchanged": 3, "affected_issues": 0})
        self.assertEqual(self.get(), after)

    def test_only_affected_exact_issue_is_rewritten(self):
        other_project = self.event("other-project", "confirm: April 12", project="DEMO-2")
        other_issue = self.event("other-issue", "confirm: April 12", issue="UAT-V2")
        base = self.event("base", "confirm: April 12")
        report = self.event("report", "report: April 19", authoritative=False, day=2)
        decisions.ingest(self.conn, [other_project, other_issue])
        self.conn.execute("""CREATE TRIGGER detect_unrelated_project_issue
            BEFORE UPDATE ON decision_issue WHEN OLD.project != 'DEMO' OR OLD.issue != 'UAT'
            BEGIN SELECT RAISE(ABORT, 'rewrote unrelated issue'); END""")
        self.assertEqual(decisions.ingest(self.conn, [base, report])["affected_issues"], 1)
        self.assert_state("confirmed", "April 12")
        self.assertIsNone(self.get("demo", "UAT"))
        self.assertEqual(self.get("DEMO-2")["current_value"], "April 12")
        self.assertEqual(self.get(issue="UAT-V2")["current_value"], "April 12")

    def test_no_last_write_wins_conflict_and_explicit_resolution(self):
        first = self.event("first", "confirm: A")
        second = self.event("second", "confirm: B", day=2)
        third = self.event("third", "replace: A -> C", day=3)
        fourth = self.event("fourth", "withdraw: B", day=4)
        decisions.ingest(self.conn, [second, first])
        row = self.assert_state("conflict")
        self.assertEqual(row["alternatives"], [
            {"value": "A", "evidence_ids": [first.evidence_id]},
            {"value": "B", "evidence_ids": [second.evidence_id]},
        ])
        decisions.ingest(self.conn, [third])
        self.assertEqual([v["value"] for v in self.assert_state("conflict")["alternatives"]], ["B", "C"])
        decisions.ingest(self.conn, [fourth])
        self.assert_state("confirmed", "C")

    def test_late_older_import_cannot_resurrect_withdrawn_value(self):
        withdrawal = self.event("withdraw", "withdraw: A", day=3)
        original = self.event("original", "confirm: A", day=1)
        duplicate_history = self.event("original-retransmitted", "confirm: A", day=2)
        decisions.ingest(self.conn, [withdrawal])
        self.assert_state("withdrawn")
        decisions.ingest(self.conn, [duplicate_history, original])
        self.assert_state("withdrawn")
        self.assertEqual(decisions.ingest(self.conn, [original])["unchanged"], 1)
        fresh = self.event("fresh", "confirm: A", day=4)
        decisions.ingest(self.conn, [fresh])
        self.assertEqual(self.assert_state("confirmed", "A")["alternatives"][0]["evidence_ids"],
                         [fresh.evidence_id])

    def test_retraction_tombstones_persist_and_correction_retraction_does_not_revive(self):
        original = self.event("first", "confirm: A")
        correction = self.event("second", "replace: A -> B", day=2)
        decisions.ingest(self.conn, [original, correction])
        self.assert_state("confirmed", "B")
        self.assertEqual(decisions.retract_evidence(self.conn, correction.evidence_id),
                         {"tombstoned": True, "affected_issues": 1})
        self.conn.commit()
        decisions.init(self.conn)
        self.assertEqual(decisions.retract_evidence(self.conn, correction.evidence_id),
                         {"tombstoned": False, "affected_issues": 0})
        self.assertEqual(decisions.ingest(self.conn, [correction])["blocked"], 1)
        row = self.assert_state("unresolved")
        self.assertEqual(row["alternatives"], [])
        self.assertEqual([e["evidence_id"] for e in row["events"]], [original.evidence_id])
        fresh = self.event("fresh", "confirm: C", day=3)
        decisions.ingest(self.conn, [fresh])
        self.assert_state("confirmed", "C")

    def test_preimport_tombstone_and_revoked_last_event(self):
        blocked = self.event("blocked", "confirm: A")
        decisions.retract_evidence(self.conn, blocked.evidence_id)
        self.assertEqual(decisions.ingest(self.conn, [blocked])["blocked"], 1)
        self.assertIsNone(self.get())
        fresh = self.event("fresh", "confirm: B", day=2)
        decisions.ingest(self.conn, [fresh])
        self.assert_state("confirmed", "B")
        decisions.retract_evidence(self.conn, fresh.evidence_id)
        self.assertIsNone(self.get())

    def test_exact_prior_target_required_and_older_target_may_arrive_later(self):
        replacement = self.event("replacement", "replace: Version-1 -> Version-2", day=3)
        alternative = self.event("non-target", "confirm: version-1", day=1)
        target = self.event("target", "confirm: Version-1", day=2)
        decisions.ingest(self.conn, [replacement, alternative])
        row = self.assert_state("unresolved")
        self.assertEqual(row["events"][-1]["effect"], "unresolved")
        decisions.ingest(self.conn, [target])
        self.assert_state("conflict")

    def test_equal_instants_have_no_arbitrary_winner(self):
        a = self.event("a", "confirm: A", ts="2026-04-01T09:00:00+08:00")
        b = self.event("b", "withdraw: A", ts="2026-04-01T01:00:00Z")
        decisions.ingest(self.conn, [b, a])
        row = self.assert_state("unresolved")
        self.assertEqual(len({e["ts"] for e in row["events"]}), 1)
        c = self.event("c", "withdraw: A", day=2)
        decisions.ingest(self.conn, [c])
        self.assert_state("withdrawn")

    def test_untrusted_ambiguous_and_quoted_text_rejected(self):
        settings = dict(evidence_id="x", project="DEMO", authoritative=True,
                        ts="2026-04-01T00:00:00Z")
        directive = "Decision [DEMO/UAT] confirm: A"
        for bad in (f"> {directive}", f"I found an old mail:\n{directive}",
                    f"{directive}\n---- forwarded message ----",
                    f"{directive}\nDecision [DEMO/UAT] confirm: B",
                    "Decision [DEMO2/UAT] confirm: A", "Decision [DEMO] confirm: A",
                    "Decision [DEMO/UAT] replace: A -> B -> C", "Decision [DEMO/UAT] replace: A -> A",
                    "Decision [DEMO/UAT] confirm: A\u2028newline", "We confirmed A for UAT"):
            with self.subTest(bad=bad):
                self.assertIsNone(decisions.parse_evidence(bad, **settings))
        for bad in ("2026-04-01", "2026-04-01T00:00:00", "2026-04-01T00:00:00-00:00",
                    "2026-04-01T00:00:00+00:99", "2026-04-32T00:00:00Z"):
            with self.subTest(timestamp=bad):
                self.assertIsNone(decisions.parse_evidence(directive, **(settings | {"ts": bad})))
        for action in ("confirm: A", "withdraw: A", "replace: A -> B"):
            self.assertIsNone(decisions.parse_evidence(f"Decision [DEMO/UAT] {action}",
                              **(settings | {"authoritative": False})))
        report = self.event("report", "report: A", authoritative=False, ts="")
        decisions.ingest(self.conn, [report])
        self.assert_state("reported")

    def test_integrity_and_no_implicit_commit(self):
        valid = self.event("valid", "confirm: A")
        nonexistent = replace(valid, evidence_id="no-original-evidence")
        self.conn.commit()
        with self.assertRaisesRegex(ValueError, "requires archived evidence"):
            decisions.ingest(self.conn, [valid, nonexistent])
        self.assertIsNone(self.get())
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM decision_event").fetchone()[0], 0)
        decisions.ingest(self.conn, [valid])
        with self.assertRaisesRegex(ValueError, "different event"):
            decisions.ingest(self.conn, [replace(valid, value="B")])
        self.assert_state("confirmed", "A")
        self.conn.rollback()
        self.assertIsNone(self.get())


if __name__ == "__main__":
    unittest.main()
