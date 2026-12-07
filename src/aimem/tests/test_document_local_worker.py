"""Cited single-file analysis neither follows links nor saves memory."""
from contextlib import closing
import os
from pathlib import Path
import tempfile
import unittest

import sqlite3

from aimem.document_local_worker import analyze, memory


class LocalDocumentTests(unittest.TestCase):
    def test_preserves_physical_locations_and_does_not_save(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            file = root / 'minutes.md'
            file.write_bytes(b'first\r\n\r\nthird\r\n')
            report = analyze(root, file.name)
            self.assertEqual(report['excerpts'], [
                {'locator': 'line:1', 'quote': 'first'},
                {'locator': 'line:3', 'quote': 'third'},
            ])
            self.assertIs(report['saved'], False)
            self.assertEqual(list(root.iterdir()), [file])
            for name in ('../minutes.md', '..\\minutes.md', 'CON.txt', 'minutes.md:extra'):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    analyze(root, name)

    def test_saving_requires_current_revision_and_retraction_is_durable(self):
        with tempfile.TemporaryDirectory(prefix='.aimem-lab-') as directory:
            lab = Path(directory)
            root = lab / 'synthetic-documents'
            root.mkdir()
            file = root / 'minutes.md'
            file.write_text('Previous text', encoding='utf-8')
            request = dict(operation='save', project='Demo', name=file.name,
                           content_id=analyze(root, file.name)['content_id'])
            db = lab / 'document-digest-lab.sqlite3'
            file.write_text('Current text', encoding='utf-8')
            with self.assertRaises(ValueError):
                memory(root, request)
            self.assertFalse(db.exists())
            request['content_id'] = analyze(root, file.name)['content_id']
            (candidate,) = memory(root, request)['memory_ids']
            with closing(sqlite3.connect(db)) as conn:
                self.assertEqual(conn.execute('SELECT status, project FROM memory').fetchone(), ('candidate', 'Demo'))
                self.assertEqual(conn.execute('SELECT locator FROM evidence').fetchone(), ('minutes.md#line:1',))
            self.assertEqual(memory(root, dict(operation='retract', memory_id=candidate)), {'retracted': True})
            self.assertEqual(memory(root, request), {'memory_ids': []})

    def test_mutation_never_creates_a_ledger_outside_the_lab(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / 'synthetic-documents'
            root.mkdir()
            with self.assertRaisesRegex(ValueError, 'synthetic document lab'):
                memory(root, dict(operation='retract', memory_id='nonexistent'))
            self.assertEqual(list(parent.iterdir()), [root])

    def test_rejects_hard_link(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / 'allowlisted'
            root.mkdir()
            outside = parent / 'outside.md'
            outside.write_text('synthetic', encoding='utf-8')
            try:
                os.link(outside, root / 'inside.md')
            except OSError:
                self.skipTest('hard links unavailable')
            with self.assertRaises(ValueError):
                analyze(root, 'inside.md')
