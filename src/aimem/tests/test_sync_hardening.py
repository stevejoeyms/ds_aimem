import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from aimem import db, promote_policy, runtime_freshness
from aimem.config import Config
from aimem.email import backfill, migrate, plan_spec
from aimem.email.backend import RecentEmailScan
from aimem.ledger import MemoryStore
from aimem.scheduler import promote_llm_candidates


class SyncHardening(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = Config(home=self.root, quality={"enabled": True})
        self.conn = db.connect(self.cfg.db_path)
        self.addCleanup(self.conn.close)
        db.init_db(self.conn)
        self.store = MemoryStore(self.conn)
        self.now = datetime(2026, 12, 1, tzinfo=timezone.utc)
        self.folder = "Account/Inbox"
        self.ids = {self.folder: ("store", "folder")}

    def test_redaction_and_replay(self):
        token = "synthetic" * 4
        value = '{"TOKEN": "' + token + '"}'
        for _ in range(2):
            self.store.add_evidence(kind="message", source_type="chat", source_id="1", excerpt=value)
            self.store.add_memory(predicate="事实", value=value, source_type="llm:test", confidence=.99)
        for table in ("memory", "evidence", "memory_fts", "evidence_fts"):
            rows = self.conn.execute("SELECT * FROM " + table).fetchall()
            self.assertEqual(len(rows), 1)
            self.assertNotIn(token, str(tuple(rows[0])))
        self.assertEqual(promote_llm_candidates(self.conn, self.cfg), 0)
        self.assertEqual(self.conn.execute("SELECT status FROM memory").fetchone()[0], "rejected")

    def test_schema_upgrade(self):
        self.store.add_memory(predicate="事实", value="keep", source_type="chat")
        with self.conn:
            for name in ("quality", "quality_at", "decay_at"):
                self.conn.execute("ALTER TABLE memory DROP COLUMN " + name)
            self.conn.execute("UPDATE meta SET value='4' WHERE key='schema_version'")
        for _ in range(2):
            db.init_db(self.conn)
        self.assertEqual(self.conn.execute("SELECT value,quality FROM memory").fetchone()[:], ("keep", None))
        saved = sqlite3.connect(str(self.cfg.db_path) + ".pre-v5")
        self.addCleanup(saved.close)
        self.assertEqual(saved.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], "4")
        self.conn.execute("UPDATE meta SET value='6' WHERE key='schema_version'")
        with self.assertRaises(ValueError):
            db.init_db(self.conn)

    def test_model_only_and_read_only_preview(self):
        for source, confidence, text in (("email", 1, "email candidate"), ("llm:x", .95, "stable preference"),
                                         ("llm:x", .81, "pending preference"), ("llm:x", .5, "low confidence")):
            self.store.add_memory(predicate="偏好", value=text, source_type=source, confidence=confidence)
        now = self.now.isoformat()
        counts = promote_policy.decide(self.conn, self.cfg, now=now)
        self.assertEqual([counts[k] for k in ("promote", "weak", "reject")], [1, 1, 1])
        later = (self.now + timedelta(days=31)).isoformat()
        changes = self.conn.total_changes
        preview = promote_policy.decide(self.conn, self.cfg, now=later, dry_run=True)
        self.assertEqual(preview["expire"], 1)
        self.assertEqual(self.conn.total_changes, changes)
        with patch("aimem.backup.journaler", side_effect=OSError):
            with self.assertRaises(OSError):
                promote_policy.decide(self.conn, self.cfg, now=later)
        self.assertEqual(promote_policy.decide(self.conn, self.cfg, now=later)["expire"], 1)
        self.assertEqual(self.conn.execute("SELECT source_type FROM memory WHERE status='candidate'").fetchone()[0], "email")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM review_decision").fetchone()[0], 3)

    def plan(self, days, limit=40):
        cfg = {"history": {"mode": "absolute", "from": (self.now - timedelta(days=days)).isoformat()}}
        plans = plan_spec.resolve_all(cfg, [self.folder], now=self.now)
        return backfill.plan_windows(self.conn, plans, self.ids, now=self.now,
                                     budget={"max_windows_per_folder": limit})

    def execute(self, plan, **options):
        scan = options.pop("scan", RecentEmailScan([]))
        return backfill.run_batch(self.conn, plan, None, self.ids, now=self.now,
                                  scan=lambda folder, identity, window: (window, scan),
                                  ingest=options.pop("ingest", lambda *args: None), **options)

    def test_no_skips_after_failure_or_truncation(self):
        for scan in (RecentEmailScan([], errors=1), RecentEmailScan([], truncated=True)):
            plan = self.plan(101)
            result = self.execute(plan, scan=scan)
            self.assertEqual(result["windows_done"], 0)
            self.assertEqual(self.plan(101).tasks[0].window.start, self.now - timedelta(days=101))
        plan = self.plan(101)
        self.assertLess(plan.tasks[0].window.end - plan.tasks[0].window.start, timedelta(days=33))
        result = self.execute(plan, ingest=lambda *args: args[-1].update(new=9, errors=1))
        self.assertEqual(result["windows_done"], 0)
        self.assertEqual(result["ingested_new"], 9)

    def test_gap_budget_resumes_exact_suffix(self):
        self.execute(self.plan(10))
        plan = self.plan(110, 1)
        self.assertEqual(len(plan.tasks), 1)
        task = plan.tasks[0]
        self.assertEqual(task.kind, "gap")
        self.assertEqual(self.execute(plan)["windows_done"], 1)
        self.assertEqual(migrate.pending_gaps(self.conn, task.scope_key)[0][0], task.window.end)
        self.execute(self.plan(110))
        self.assertFalse(migrate.pending_gaps(self.conn, task.scope_key))
        self.ids[self.folder] = ("other", "folder")
        self.assertEqual(self.plan(110).tasks[0].window.start, self.now - timedelta(days=110))

    def test_changed_worker(self):
        with patch.object(runtime_freshness, "_MEM_FINGERPRINT", None):
            self.assertFalse(runtime_freshness.freshness(self.conn, self.root)["stale_runtime"])
            (self.root / "scheduler.py").write_text("changed")
            self.assertTrue(runtime_freshness.freshness(self.conn, self.root)["stale_runtime"])

    def test_bound_folder_ingests_real_ledger_and_resumes(self):
        from aimem.email.backend import EmailFull, EmailHit
        from aimem.scheduler import _sync_email
        self.cfg.email = dict(scoped_folders=[self.folder], plugin_outlook_identities=self.ids,
                              history={"mode": "interval", "from": "2026-01-01T00:00:00+00:00",
                                       "to": "2026-03-01T00:00:00+00:00"})
        scans = []

        class Backend:
            def folder_identity(self, folder):
                return ("store", "folder")

            def scan_window(self, folder, window, *, expected_identity, limit):
                scans.append(window)
                return RecentEmailScan([EmailHit(str(window.start))])

            def read_in_folder(self, entry, folder, **kwargs):
                return EmailFull(entry, subject="Synthetic mail", body="Evidence paragraph")

            def close(self):
                pass

        first = _sync_email(self.cfg, self.store, Backend)
        self.assertEqual((first["status"], first["new"], first["windows_done"]), ("ok", 2, 2))
        self.assertEqual(_sync_email(self.cfg, self.store, Backend)["windows_total"], 0)
        self.assertEqual(len(scans), 2)
