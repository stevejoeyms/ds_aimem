"""Explicit preference projection: provenance, timeliness, and revocation."""
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from aimem import dreaming
from aimem.db import connect, init_db
from aimem.ledger import MemoryStore
from aimem.util import content_hash


class DreamingTest(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        init_db(self.conn)
        self.assertEqual(dreaming.snapshot(self.conn), {})
        dreaming.init(self.conn)
        self.conn.commit()
        self.counter = 0

    def evidence(self, text, *, kind="session_message", source_type="dsh", speaker="user",
                 ts="2026-01-04T00:00:00Z"):
        self.counter += 1
        return MemoryStore(self.conn).add_evidence(kind=kind, source_type=source_type,
                source_id="session-synthetic", locator=str(self.counter), speaker=speaker,
                ts=ts, excerpt=text, content_hash=content_hash(text))

    def ingest(self, eid, text, **overrides):
        args = {"text": text, "source_type": "dsh", "role": "user", "trusted_owner": True}
        args.update(overrides)
        return dreaming.ingest(self.conn, eid, **args)

    def test_incremental_idempotent_and_ordered_with_exact_backlinks(self):
        cmds = ["Preference [language]: zh-CN", "Preference [language]: en",
                "Preference [answer_order]: conclusion-first", "Preference [verbosity]: concise"]
        ids = [self.evidence(cmds[0]), self.evidence(cmds[1], ts="2026-01-03T12:01:00-12:00"),
               self.evidence(cmds[2]), self.evidence(cmds[3])]
        for i in (1, 3, 0, 2):
            self.assertTrue(self.ingest(ids[i], cmds[i]))
            self.assertFalse(self.ingest(ids[i], cmds[i]))
        self.assertEqual(dreaming.snapshot(self.conn), {
            "language": {"value": "en", "evidence_ids": [ids[1]]},
            "answer_order": {"value": "conclusion-first", "evidence_ids": [ids[2]]},
            "verbosity": {"value": "concise", "evidence_ids": [ids[3]]},
        })

    def test_requires_trusted_owner_and_matching_original(self):
        text = "Preference [verbosity]: concise"
        eid = self.evidence(text)
        for args in ({"trusted_owner": False}, {"trusted_owner": 1}, {"role": "assistant"},
                     {"role": "schedule"}, {"role": "tool"}, {"role": "system"},
                     {"source_type": "email_outlook"}, {"source_type": "llm"}):
            with self.subTest(args=args):
                self.assertFalse(self.ingest(eid, text, **args))
        for attrs in ({"kind": "tool_output"}, {"source_type": "email_outlook"},
                      {"speaker": "assistant"}, {"ts": "2026-01-04T00:00:00"}):
            with self.subTest(attrs=attrs):
                self.assertFalse(self.ingest(self.evidence(text, **attrs), text))
        self.assertFalse(self.ingest(eid, "Preference [verbosity]: detailed"))
        self.assertFalse(self.ingest("does-not-exist", text))
        self.assertEqual(dreaming.snapshot(self.conn), {})

    def test_no_quotes_one_off_requests_partial_messages_or_freeform_values(self):
        for text in ("Please be concise today", "'Preference [verbosity]: concise'",
                     "Preference [verbosity]: concise\nonly today", "Preference [name]: Bob",
                     "Preference [verbosity]: concise\n", "Preference [verbosity]: banana"):
            with self.subTest(text=text):
                self.assertFalse(self.ingest(self.evidence(text), text))
        text = "Preference [verbosity]: concise"
        self.assertFalse(self.ingest(self.evidence(" " + text), text))
        self.assertEqual(dreaming.snapshot(self.conn), {})

    def test_revoked_latest_does_not_revive_previous(self):
        old = "Preference [verbosity]: concise"
        new = "Preference [verbosity]: detailed"
        eid1, eid2 = self.evidence(old), self.evidence(new, ts="2026-01-05T00:00:00Z")
        self.assertTrue(self.ingest(eid1, old))
        self.assertTrue(self.ingest(eid2, new))
        self.assertTrue(dreaming.revoke(self.conn, eid2))
        self.assertFalse(dreaming.revoke(self.conn, eid2))
        self.assertFalse(self.ingest(eid2, new))
        self.assertEqual(dreaming.snapshot(self.conn), {})
        self.assertEqual(self.conn.execute("SELECT excerpt FROM evidence WHERE evidence_id=?", (eid2,)).fetchone()[0], new)
        fresh = self.evidence(old, ts="2026-01-06T00:00:00Z")
        self.assertTrue(self.ingest(fresh, old))
        self.assertEqual(dreaming.snapshot(self.conn)["verbosity"]["evidence_ids"], [fresh])

    def test_same_instant_conflicts_are_not_resolved_by_import_order(self):
        a, b = "Preference [language]: en", "Preference [language]: zh-CN"
        eid1, eid2 = self.evidence(a), self.evidence(b, ts="2026-01-04T08:00:00+08:00")
        self.assertTrue(self.ingest(eid2, b))
        self.assertTrue(self.ingest(eid1, a))
        self.assertEqual(dreaming.snapshot(self.conn), {})
        dreaming.revoke(self.conn, eid2)
        self.assertEqual(dreaming.snapshot(self.conn), {})

    def test_unset_does_not_revive_previous_and_does_not_touch_other_fields(self):
        for text, day in (("Preference [verbosity]: concise", 4),
                          ("Preference [language]: en", 4),
                          ("Preference [verbosity]: unset", 5)):
            eid = self.evidence(text, ts=f"2026-01-{day:02d}T00:00:00Z")
            self.assertTrue(self.ingest(eid, text))
        self.assertEqual(set(dreaming.snapshot(self.conn)), {"language"})
        self.assertTrue(dreaming.revoke(self.conn, eid))
        self.assertEqual(set(dreaming.snapshot(self.conn)), {"language"})

    def test_revoke_before_projection_and_restore_with_sidecar(self):
        text = "Preference [verbosity]: concise"
        eid = self.evidence(text)
        self.assertTrue(dreaming.revoke(self.conn, eid))
        self.assertFalse(self.ingest(eid, text))
        self.conn.commit()
        with TemporaryDirectory() as scratch:
            path = Path(scratch) / "test.db"
            with closing(connect(path)) as backup:
                self.conn.backup(backup)
            with closing(connect(path)) as restored:
                self.assertFalse(dreaming.ingest(restored, eid, text=text, source_type="dsh",
                                                 role="user", trusted_owner=True))
                self.assertEqual(dreaming.snapshot(restored), {})

    def test_journal_replays_when_restoring_snapshot_taken_before_revocation(self):
        from aimem import backup
        from aimem.config import Config
        text = "Preference [verbosity]: concise"
        eid = self.evidence(text)
        self.assertTrue(self.ingest(eid, text))
        self.conn.commit()
        with TemporaryDirectory() as scratch:
            cfg = Config(home=Path(scratch))
            with closing(connect(cfg.db_path)) as live:
                self.conn.backup(live)
            old = backup.snapshot(cfg, "before-preference-revocation")
            with closing(connect(cfg.db_path)) as live:
                self.assertTrue(dreaming.revoke_durably(cfg, live, eid))
                self.assertEqual(dreaming.snapshot(live), {})
            self.assertEqual(backup.restore(cfg, old)["events_replayed"], 1)
            with closing(connect(cfg.db_path)) as restored:
                self.assertEqual(dreaming.snapshot(restored), {})
                self.assertFalse(dreaming.ingest(restored, eid, text=text, source_type="dsh",
                                                 role="user", trusted_owner=True))

    def test_missing_evidence_stays_unavailable_without_resurrecting_old_value(self):
        text = "Preference [verbosity]: concise"
        self.assertTrue(self.ingest(self.evidence(text), text))
        text = "Preference [verbosity]: detailed"
        eid = self.evidence(text, ts="2026-01-05T00:00:00Z")
        self.assertTrue(self.ingest(eid, text))
        self.conn.execute("DELETE FROM evidence WHERE evidence_id=?", (eid,))
        self.assertEqual(dreaming.snapshot(self.conn), {})

    def test_snapshot_bounds_citations_and_ignores_retracted_ledger_support(self):
        text = "Preference [language]: en"
        ids = [self.evidence(text) for _ in range(6)]
        for eid in ids:
            self.assertTrue(self.ingest(eid, text))
        self.assertEqual(dreaming.snapshot(self.conn)["language"]["evidence_ids"], sorted(ids)[:3])
        store = MemoryStore(self.conn)
        memory_id, _, _ = store.add_memory(
            subject="user", predicate="preference", value="en", status="active",
            source_type="dsh", evidence_id=ids[0])
        for eid in ids[1:]:
            store.link_evidence(memory_id, eid)
        self.assertTrue(store.retract(memory_id))
        self.assertEqual(dreaming.snapshot(self.conn), {})

    def test_caller_controls_commit(self):
        text = "Preference [language]: en"
        eid = self.evidence(text)
        self.conn.commit()
        self.assertTrue(self.ingest(eid, text))
        self.conn.rollback()
        self.assertEqual(dreaming.snapshot(self.conn), {})
        self.assertTrue(self.ingest(eid, text))
        self.conn.commit()
        self.assertTrue(dreaming.revoke(self.conn, eid))
        self.conn.rollback()
        self.assertEqual(dreaming.snapshot(self.conn)["language"]["evidence_ids"], [eid])
