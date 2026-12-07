"""Synthetic-only tests for the panel's one-shot stdin contract."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from aimem import document_panel_worker as worker


class PanelWorkerTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.source = self.root / 'source'
        self.store = self.root / 'store'
        self.source.mkdir()
        self.store.mkdir()
        self.file = self.source / 'selected.txt'
        self.file.write_text('Synthetic UAT date is Thursday', encoding='utf-8')
        self.env = {**os.environ, 'PYTHONPATH': str(Path(worker.__file__).resolve().parents[1])}

    def call(self, request, *args):
        if not isinstance(request, bytes):
            request = json.dumps(request).encode('utf-8')
        proc = subprocess.run([sys.executable, '-B', '-m', 'aimem.document_panel_worker', *args],
                              input=request, capture_output=True, timeout=15, env=self.env)
        self.assertEqual(proc.stderr, b'')
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(len(proc.stdout.splitlines()), 1)
        return json.loads(proc.stdout)

    def request(self, action, **extra):
        return {'action': action, 'project': '示例', 'store': str(self.store), **extra}

    def commit(self, request, proof):
        return self.call({'action': 'commit', 'request': request, 'proof': proof})

    def test_file_preview_save_search_retract(self):
        just_preview = self.call({'action': 'file', 'path': str(self.file)})
        self.assertNotIn('proof', just_preview)
        request = self.request('file', path=str(self.file))
        preview = self.call(request)
        self.assertEqual(preview['result']['excerpts'], [
            {'locator': 'line:1', 'quote': 'Synthetic UAT date is Thursday'}])
        self.assertEqual(list(self.store.iterdir()), [])
        candidate, = self.commit(request, preview['proof'])['result']['candidate_ids']
        search = self.request('search', question='UAT date?')
        hit, = self.call(search)['result']['citations']
        self.assertEqual(hit['memory_id'], candidate)
        self.assertEqual(hit['locator'], str(self.file) + '#line:1')
        self.assertEqual(self.call({**search, 'project': 'Other'})['result']['citations'], [])
        retract = self.request('retract', candidate_id=candidate)
        self.assertEqual(self.call({**retract, 'project': 'Other'}), {'error': 'candidate_not_found'})
        proof = self.call(retract)['proof']
        self.assertTrue(self.commit(retract, proof)['result']['retracted'])
        self.assertEqual(self.call(search)['result']['citations'], [])
        self.assertEqual(self.commit(retract, proof), {'error': 'stale_preview'})

    def test_file_proof_binds_exact_request_source_and_store(self):
        request = self.request('file', path=str(self.file))
        proof = self.call(request)['proof']
        self.assertEqual(self.commit({**request, 'project': 'Other'}, proof), {'error': 'stale_preview'})
        self.file.write_text('Synthetic UAT date is Saturday', encoding='utf-8')
        self.assertEqual(self.commit(request, proof), {'error': 'stale_preview'})
        self.assertEqual(list(self.store.iterdir()), [])
        proof = self.call(request)['proof']
        another = self.source / 'another.md'
        another.write_text('Synthetic other document', encoding='utf-8')
        changed = {**request, 'path': str(another)}
        self.commit(changed, self.call(changed)['proof'])
        self.assertEqual(self.commit(request, proof), {'error': 'stale_preview'})

    def test_directory_snapshot_incremental_and_retry(self):
        request = self.request('directory', path=str(self.source))
        preview = self.call(request)
        self.assertEqual(len(preview['result']['additions']), 1)
        extra = self.source / 'extra.md'
        extra.write_bytes(b'\xff')
        self.assertEqual(self.commit(request, preview['proof']), {'error': 'stale_preview'})
        self.assertEqual(list(self.store.iterdir()), [])
        response = self.commit(request, self.call(request)['proof'])['result']
        self.assertEqual([item['name'] for item in response['processed']], [self.file.name])
        self.assertEqual(response['failures'], [{'name': extra.name, 'error': 'file_unreadable'}])
        extra.write_text('Synthetic integration tests run on Wednesday', encoding='utf-8')
        self.file.unlink()
        preview = self.call(request)
        self.assertEqual(preview['result']['removed'], [self.file.name])
        self.assertEqual([entry['name'] for entry in preview['result']['additions']], [extra.name])
        self.assertTrue(self.commit(request, preview['proof'])['result']['applied'])
        preview = self.call(request)
        self.assertEqual(preview['result']['unchanged'], [extra.name])
        self.assertEqual(list(self.source.iterdir()), [extra])
        self.assertNotEqual(self.call(self.request('search', question='UAT'))['result']['citations'], [])

    def test_invalid_protocol_never_discloses_raw_input(self):
        for value in (b'yes', b'{"action":"file","action":"MARKER"}', b'\xff', b'x' * 32769,
                      self.request('file', path=str(self.file), save=True),
                      {'action': 'commit', 'token': 'MARKER'},
                      self.request('file', path=str(self.file), xlsx_window=[True, 1, 1, 1, 1])):
            self.assertEqual(self.call(value), {'error': 'invalid_request'})
        self.assertEqual(self.call({'action': 'file', 'path': str(self.file)}, '--yes'),
                         {'error': 'invalid_request'})
        self.assertEqual(list(self.store.iterdir()), [])

    def test_unsafe_paths_and_foreign_database_are_refused(self):
        for path in ('relative-MARKER.txt', '//server/share/MARKER.txt',
                     str(self.source) + '/../source/selected.txt', r'\\?\C:\MARKER.txt'):
            self.assertEqual(self.call({'action': 'file', 'path': path}), {'error': 'invalid_path'})
        foreign = self.store / worker.cli.DB_NAME
        foreign.write_text('PRIVATE-MARKER', encoding='utf-8')
        self.assertEqual(self.call(self.request('search', question='UAT')), {'error': 'operation_failed'})
        self.assertEqual(foreign.read_text(encoding='utf-8'), 'PRIVATE-MARKER')

    def test_document_hardlink_is_refused(self):
        surface = self.source / 'alias.txt'
        try:
            os.link(self.file, surface)
        except OSError:
            self.skipTest('Hardlinks unavailable on test volume')
        self.assertEqual(self.call({'action': 'file', 'path': str(surface)}), {'error': 'operation_failed'})


if __name__ == '__main__':
    unittest.main()
