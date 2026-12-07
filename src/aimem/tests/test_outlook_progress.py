from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import tempfile
import unittest

from aimem.email.progress import advance, plan


class OutlookProgressTest(unittest.TestCase):
    def test_batches_survive_restart_and_failed_scan_does_not_advance(self):
        floor = datetime(2026, 1, 1, tzinfo=timezone.utc)
        now = floor + timedelta(days=2, minutes=1, seconds=15)
        options = dict(folder="Mailbox/Projects", store_id="store", folder_id="folder",
                       history_from=floor, now=now)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "progress.sqlite"
            with sqlite3.connect(path) as db:
                key, first = plan(db, **options)
                self.assertEqual(first.start, floor)
                self.assertFalse(advance(db, "unplanned", first, complete=True))
                self.assertFalse(advance(db, key, first, complete=False))
                self.assertEqual(plan(db, **options), (key, first))
                self.assertTrue(advance(db, key, first, complete=True))
            db.close()
            with sqlite3.connect(path) as db:
                _, second = plan(db, **options)
                self.assertEqual(second.start, first.end)
                self.assertTrue(advance(db, key, second, complete=True))
                db.rollback()
                self.assertEqual(plan(db, **options)[1], second)
                self.assertFalse(advance(db, key, first, complete=True))
                self.assertTrue(advance(db, key, second, complete=True))
                _, last = plan(db, **options)
                self.assertEqual(last.end - last.start, timedelta(minutes=1))
                self.assertTrue(advance(db, key, last, complete=True))
                self.assertIsNone(plan(db, **options)[1])
                _, daily = plan(db, **{**options, "now": now + timedelta(minutes=5)})
                self.assertEqual(daily.start, last.end)
                self.assertEqual(daily.end - daily.start, timedelta(minutes=5))
                other_key, other = plan(db, **{**options, "folder_id": "replacement"})
                self.assertNotEqual(other_key, key)
                self.assertEqual(other.start, floor)
            db.close()

    def test_sync_resumes_after_error_and_shrinks_dense_batch(self):
        from contextlib import closing
        from aimem.config import Config
        from aimem.db import connect, init_db
        from aimem.email.backend import EmailFull, EmailHit, RecentEmailScan
        from aimem.ledger import MemoryStore
        from aimem.scheduler import _sync_email

        floor = datetime(2020, 1, 1, tzinfo=timezone.utc)
        opened, scanned = [], []
        failures = {'retry'}

        class Backend:
            def folder_identity(self, folder):
                return ('store', 'folder')

            def scan_window(self, folder, window, *, expected_identity):
                scanned.append(window)
                if window.end - window.start > timedelta(hours=12):
                    return RecentEmailScan([], truncated=True)
                return RecentEmailScan([EmailHit('first'), EmailHit('retry')] if window.start == floor else [])

            def read_in_folder(self, entry, folder, *, window, expected_identity, max_chars):
                opened.append(entry)
                if entry in failures:
                    raise RuntimeError('simulated read failure')
                return EmailFull(entry, subject='Synthetic mail', body='Evidence paragraph')

            def close(self):
                pass

        with tempfile.TemporaryDirectory() as root:
            cfg = Config(home=Path(root), email={'scoped_folders': ['Mailbox/Projects'],
                         'plugin_outlook_history_from': floor.isoformat()})
            with closing(connect(cfg.db_path)) as db:
                init_db(db)
                failed = _sync_email(cfg, MemoryStore(db), Backend)
                self.assertEqual((failed['status'], failed['new'], failed['errors'],
                                  failed['batches_completed']), ('partial', 1, 1, 0))
            failures.clear()
            with closing(connect(cfg.db_path)) as db:
                retried = _sync_email(cfg, MemoryStore(db), Backend)
                self.assertEqual((retried['new'], retried['seen'], retried['batches_completed'],
                                  retried['folders_pending']), (1, 1, 1, 1))
            with closing(connect(cfg.db_path)) as db:
                following = _sync_email(cfg, MemoryStore(db), Backend)
                self.assertEqual(following['batches_completed'], 1)
            self.assertEqual(opened, ['first', 'retry', 'retry'])
            self.assertEqual(scanned[1], scanned[3])
            self.assertEqual(scanned[4].start, scanned[3].end)

    def test_late_mail_recheck_resumes_without_disturbing_forward_checkpoint(self):
        from contextlib import closing
        from aimem.config import Config
        from aimem.db import connect, init_db
        from aimem.email.backend import EmailFull, EmailHit, RecentEmailScan
        from aimem.ledger import MemoryStore
        from aimem.scheduler import _sync_email_folder

        floor = datetime(2026, 1, 1, tzinfo=timezone.utc)
        day = timedelta(days=1)
        minute = timedelta(minutes=1)
        received = {'initial': floor + minute}
        opened = []
        broken = set()
        dense = set()

        class Backend:
            def folder_identity(self, folder):
                return ('store', 'folder')

            def scan_window(self, folder, window, *, expected_identity):
                assert expected_identity == ('store', 'folder')
                if window.start in dense:
                    return RecentEmailScan([], truncated=True)
                return RecentEmailScan([EmailHit(k) for k, t in received.items() if window.start <= t < window.end])

            def read_in_folder(self, entry, folder, *, window, expected_identity, max_chars):
                assert window.start <= received[entry] < window.end
                opened.append(entry)
                if entry in broken:
                    raise RuntimeError('simulated late body read failure')
                return EmailFull(entry, subject='Synthetic mail', body='Evidence paragraph')

            def close(self):
                pass

        with tempfile.TemporaryDirectory() as root:
            cfg = Config(home=Path(root), email={'plugin_outlook_history_from': floor.isoformat()})

            def sync(now):
                with closing(connect(cfg.db_path)) as db:
                    init_db(db)
                    result = _sync_email_folder(cfg, MemoryStore(db), Backend, 'Account/CAC', scoped=True, now=now)
                    covered, = db.execute('SELECT covered_to FROM outlook_progress').fetchone()
                    check = db.execute('SELECT next_at, stop_at FROM outlook_recheck').fetchone()
                    return result, datetime.fromisoformat(covered), tuple(map(datetime.fromisoformat, check)) if check else None

            self.assertEqual(sync(floor + day)[1:], (floor + day, None))
            received.update(late=floor + 2 * minute, retry=floor + 3 * minute,
                            outside=floor - minute, forward=floor + day + minute)
            broken.add('retry')
            failed, covered, check = sync(floor + 2 * day)
            self.assertEqual((failed['new'], failed['recheck_errors'], failed['recheck_folders_pending']), (2, 1, 1))
            self.assertEqual((covered, check), (floor + 2 * day, (floor, floor + day)))
            broken.clear()
            retried, covered, check = sync(floor + 2 * day)
            self.assertEqual((retried['status'], retried['new'], retried['seen'], retried['recheck_batches_completed']),
                             ('ok', 1, 2, 1))
            self.assertEqual((covered, check), (floor + 2 * day, (floor + day, floor + day)))
            self.assertNotIn('recheck_batches_completed', sync(floor + 2 * day)[0])
            dense.add(floor)
            blocked, covered, check = sync(floor + 3 * day)
            self.assertEqual((blocked['dense_windows'], blocked['recheck_folders_pending'], blocked['batches_completed']), (1, 1, 1))
            self.assertEqual((covered, check), (floor + 3 * day, (floor, floor + 2 * day)))
            dense.clear()
            resumed, covered, check = sync(floor + 4 * day)
            self.assertEqual((resumed['recheck_batches_completed'], resumed['recheck_folders_pending']), (1, 1))
            self.assertEqual((covered, check), (floor + 4 * day, (floor + day, floor + 2 * day)))
            self.assertEqual(opened, ['initial', 'forward', 'late', 'retry', 'retry'])

    def test_future_or_subminute_history_start(self):
        with sqlite3.connect(":memory:") as db:
            floor = datetime(2026, 1, 2, tzinfo=timezone.utc)
            options = dict(folder="Mailbox/Folder", store_id="store", folder_id="folder",
                           history_from=floor, now=floor - timedelta(minutes=1))
            self.assertIsNone(plan(db, **options)[1])
            with self.assertRaises(ValueError):
                plan(db, **{**options, "history_from": floor + timedelta(seconds=1)})
        db.close()
