from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from aimem.document_local_worker import analyze, memory
from aimem.document_recall import index, search


class DocumentRecallTest(unittest.TestCase):
    def test_save_reopen_search_backup_retract_and_reimport(self):
        with tempfile.TemporaryDirectory(prefix='.aimem-lab-') as tmp:
            path = Path(tmp)
            root = path / 'synthetic-documents'
            root.mkdir()
            name = 'review.md'
            (root / name).write_text('验收会议安排在周四。', encoding='utf8')
            db = path / 'document-digest-lab.sqlite3'
            request = dict(operation='search', project='Alpha', question='验收会议安排在哪天？')
            preview = analyze(root, name)
            self.assertFalse(memory(root, request)['citations'])
            self.assertFalse(db.exists())
            save = dict(operation='save', project='Alpha', name=name, content_id=preview['content_id'])
            mid, = memory(root, save)['memory_ids']
            hit, = memory(root, request)['citations']
            self.assertEqual((hit['locator'], hit['excerpt']), ('review.md#line:1', '验收会议安排在周四。'))
            self.assertFalse(memory(root, {**request, 'project': 'Beta'})['citations'])
            self.assertFalse(memory(root, {**request, 'question': '天气怎么样？'})['citations'])
            ghost = '请问何时验证交付？'
            fake = [1.0] + [0.0] * 511
            with patch('aimem.document_recall._embed_texts', return_value=[fake]) as embed:
                with closing(sqlite3.connect(db)) as original, closing(sqlite3.connect(path / 'restored.db')) as restored:
                    self.assertEqual(index(original, 'Alpha', 8951), 1)
                    original.backup(restored)
                    self.assertEqual(restored.execute('PRAGMA integrity_check').fetchone(), ('ok',))
                    self.assertFalse(search(restored, 'Alpha', ghost)['citations'])
                    vec_hit, = search(restored, 'Alpha', ghost, port=8951)['citations']
                    self.assertEqual((vec_hit['memory_id'], vec_hit['method']), (mid, 'vector'))
                    self.assertTrue(memory(root, dict(operation='retract', memory_id=mid))['retracted'])
                    self.assertEqual(original.execute('SELECT count(*) FROM memory_embedding').fetchone(), (0,))
                    self.assertFalse(search(original, 'Alpha', ghost, port=8951)['citations'])
                    self.assertEqual(embed.call_count, 2)
            self.assertFalse(memory(root, request)['citations'])
            self.assertFalse(memory(root, save)['memory_ids'])
