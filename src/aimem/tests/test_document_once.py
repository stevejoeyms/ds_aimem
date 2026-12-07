"""Focused, filesystem-free checks for one-time document evidence."""
import sqlite3
import unittest

from aimem.db import init_db
from aimem.document_once import Document, Unit, store_points, validate_points
from aimem.ledger import MemoryStore


class DocumentOnceTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(':memory:')
        self.addCleanup(self.conn.close)
        self.conn.row_factory = sqlite3.Row
        init_db(self.conn)
        self.store = MemoryStore(self.conn)
        self.document = Document('synthetic-revision', 'synthetic.md', (
            Unit('line:3', 'A 项目周四上线。'), Unit('line:4', 'B 项目尚未确认。')))
        self.first = dict(locator='line:3', quote='A 项目周四上线。', summary='A 周四上线')
        self.second = dict(locator='line:4', quote='B 项目尚未确认。', summary='B 待定')

    def validate(self, *points):
        return validate_points(self.document, {'content_id': self.document.content_id, 'points': list(points)})

    def test_quote_at_wrong_location_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'exact quote'):
            self.validate(dict(self.first, locator='line:4'))
        self.assertEqual(self.conn.execute('SELECT count(*) FROM evidence').fetchone()[0], 0)

    def test_rephrasing_does_not_restore_revoked_location(self):
        first, second = store_points(self.store, self.document, self.validate(self.first, self.second), 'Demo')
        self.assertTrue(self.store.retract(first))
        replacement = dict(self.first, summary='A 的上线日为周四')
        self.assertEqual(store_points(self.store, self.document, self.validate(replacement, self.second), 'Demo'), [second])
        self.assertEqual(self.store.get(first)['status'], 'retracted')
        self.assertEqual(self.store.get(second)['status'], 'candidate')
        self.assertEqual(self.conn.execute('SELECT count(*) FROM memory').fetchone()[0], 2)
