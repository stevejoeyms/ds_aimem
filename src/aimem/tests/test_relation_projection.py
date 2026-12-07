import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aimem import graph, relation_projection as projection
from aimem.config import Config
from aimem.db import init_db
from aimem.ledger import MemoryStore
from aimem.scheduler import sync


class RelationProjectionTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        init_db(self.db)
        self.store = MemoryStore(self.db)

    def add(self, text, source='dsh'):
        return self.store.add_evidence(kind='session_message', speaker='user', source_type=source,
                                       source_id='fixture', locator=text, excerpt=text)

    def test_bounded_projection_replay_and_graph_backlink(self):
        eid = self.add('aimem uses SQLite.')
        self.add('unrelated question?')
        self.add('aimem uses FTS5.', 'email_outlook')
        self.db.commit()
        first = projection.refresh(self.db, business_relations=False, limit=1)
        self.assertEqual(first, dict(status='partial', processed=1, pending=True, edges_projected=1))
        second = projection.refresh(self.db, business_relations=False, limit=1)
        self.assertEqual(second, dict(status='ok', processed=1, pending=False, edges_projected=0))
        with patch.object(projection, 'evidence_relations', side_effect=AssertionError('reparsed')):
            self.assertEqual(projection.refresh(self.db, business_relations=False)['processed'], 0)
        graph.rebuild(self.db, relations=projection.iter_current(self.db, business_relations=False))
        self.assertEqual([r[0] for r in self.db.execute('SELECT evidence_id FROM graph_edge')], [eid])
        self.db.execute('UPDATE evidence SET excerpt=? WHERE evidence_id=?', ('aimem uses FTS5.', eid))
        self.assertEqual(list(projection.iter_current(self.db, business_relations=False)), [])
        self.db.commit()
        self.assertEqual(projection.refresh(self.db, business_relations=False)['processed'], 1)
        self.assertEqual(next(projection.iter_current(self.db, business_relations=False))['dst'], 'FTS5')
        self.db.execute('DELETE FROM evidence WHERE evidence_id=?', (eid,))
        graph.rebuild(self.db, relations=projection.iter_current(self.db, business_relations=False))
        self.assertFalse(self.db.execute('SELECT 1 FROM graph_edge').fetchone())

    def test_version_switch_and_failed_batch_are_atomic(self):
        self.add('aimem uses SQLite.')
        self.add('aimem uses FTS5.')
        self.db.commit()
        projection.refresh(self.db, business_relations=False)
        self.assertFalse(list(projection.iter_current(self.db, business_relations=True)))
        with patch.object(projection, 'RULE_VERSION', 2):
            actual = projection.evidence_relations
            with patch.object(projection, 'evidence_relations', side_effect=[actual('unused', ''), RuntimeError()]):
                with self.assertRaises(RuntimeError):
                    projection.refresh(self.db, business_relations=False)
            self.assertFalse(list(projection.iter_current(self.db, business_relations=False)))
            self.assertEqual(projection.refresh(self.db, business_relations=False)['processed'], 2)

    def test_sync_reports_failure_then_recovers_without_source_reparse(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(home=Path(tmp), sources={}, email={'sync_enabled': False}, backup={'daily': False})
            with patch.object(projection, 'refresh', side_effect=RuntimeError('private details')):
                failed = sync(cfg)
            self.assertEqual(failed['dreaming'], {'status': 'failed', 'error_type': 'RuntimeError'})
            self.assertEqual(sync(cfg)['dreaming']['status'], 'ok')
