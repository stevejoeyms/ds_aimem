import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aimem import backup, decisions
from aimem.cli import main
from aimem.config import Config
from aimem.db import connect, init_db
from aimem.ledger import MemoryStore


class DecisionRestoreTest(unittest.TestCase):
    def test_cli_revocation_survives_restore_and_import(self):
        with tempfile.TemporaryDirectory() as home, patch.dict('os.environ', {'AIMEM_HOME': home}):
            cfg = Config()
            ts = '2026-11-25T12:00:00+00:00'
            with contextlib.closing(connect(cfg.db_path)) as conn, conn:
                init_db(conn)
                decisions.init(conn)
                eid = MemoryStore(conn).add_evidence(kind='email', source_type='email_outlook',
                                                    source_id='fixture', excerpt='confirm', ts=ts)
                event = decisions.parse_evidence('Decision [CAC/UAT] confirm: April 19',
                                                evidence_id=eid, ts=ts, project='CAC', authoritative=True)
                self.assertEqual(decisions.ingest(conn, [event])['inserted'], 1)
            prior = backup.snapshot(cfg, 'prior')
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(['decision', 'retract-evidence', eid]), 0)
                self.assertEqual(main(['decision', 'retract-evidence', 'future-id']), 0)
            # Out-of-order/misleading snapshot names cannot suppress a decision revocation.
            renamed = Path(prior).with_name('memory-20991231T235959-prior.db')
            Path(prior).rename(renamed)
            self.assertEqual(backup.restore(cfg, renamed)['events_replayed'], 2)
            with contextlib.closing(connect(cfg.db_path)) as conn:
                self.assertIsNone(decisions.get_issue(conn, 'CAC', 'UAT'))
                self.assertEqual(decisions.ingest(conn, [event])['blocked'], 1)
                self.assertIsNotNone(conn.execute('SELECT 1 FROM evidence WHERE evidence_id=?', (eid,)).fetchone())
                self.assertIsNotNone(conn.execute('SELECT 1 FROM decision_tombstone WHERE evidence_id=?', ('future-id',)).fetchone())

    def test_journal_failure_does_not_commit_cli_revocation(self):
        with tempfile.TemporaryDirectory() as home, patch.dict('os.environ', {'AIMEM_HOME': home}):
            with patch('aimem.backup.record_decision_revocation', side_effect=OSError('disk')):
                with self.assertRaises(OSError):
                    main(['decision', 'retract-evidence', 'future-id'])
            with contextlib.closing(connect(Config().db_path)) as conn:
                self.assertIsNone(conn.execute('SELECT 1 FROM decision_tombstone').fetchone())
