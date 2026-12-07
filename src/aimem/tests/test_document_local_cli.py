from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from aimem import document_local_cli as cli


class Terminal(StringIO):
    def isatty(self):
        return True


class LocalDocumentCliTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.docs = self.root / 'docs'
        self.store = self.root / 'isolated'
        self.docs.mkdir()
        self.store.mkdir()
        self.db = self.store / cli.DB_NAME
        self.main_db = self.root / 'memory.db'
        with closing(sqlite3.connect(self.main_db)) as conn, conn:
            conn.execute('CREATE TABLE sentinel(value)')
            conn.execute('INSERT INTO sentinel VALUES (42)')
        self.main_bytes = self.main_db.read_bytes()
        self.addCleanup(lambda: self.assertEqual(self.main_db.read_bytes(), self.main_bytes))
        env = patch.dict(os.environ, {'AIMEM_HOME': str(self.root)})
        env.start()
        self.addCleanup(env.stop)

    def invoke(self, *args, answer='', tty=True, project='Alpha', scoped=True):
        out, err = (Terminal() if tty else StringIO()), StringIO()
        if scoped:
            args = (*args, '--project', project, '--store', self.store)
        with redirect_stdout(out), redirect_stderr(err), patch('sys.stdin', Terminal(answer) if tty else StringIO(answer)):
            status = cli.main([str(x) for x in args])
        decoder = json.JSONDecoder()
        wire = out.getvalue().strip()
        objects = []
        while wire:
            doc, end = decoder.raw_decode(wire)
            objects.append(doc)
            wire = wire[end:].lstrip()
        return status, objects, err.getvalue()

    def test_file_preview_confirmation_search_limit_and_retraction(self):
        file = self.docs / 'sample.md'
        file.write_text('验收会议在周三\n验收会议在周四\n验收会议在周五\n验收会议在周六', encoding='utf-8')
        status, [preview], _ = self.invoke('file', file, scoped=False)
        self.assertEqual(status, 0)
        self.assertFalse(preview['saved'])
        self.assertFalse(self.db.exists())
        status, [plan], _ = self.invoke('file', file, '--save', answer='no\n')
        self.assertEqual(status, 2)
        self.assertFalse(plan['saved'])
        status, _, err = self.invoke('file', file, '--save', answer='yes\n', tty=False)
        self.assertEqual(status, 1)
        self.assertIn('interactive terminal', err)
        self.assertFalse(self.db.exists())
        status, [_, saved], err = self.invoke('file', file, '--save', answer='yes\n')
        self.assertEqual(status, 0, err)
        self.assertEqual(len(saved['candidate_ids']), 4)
        self.assertFalse(saved['confirmed_decision'])
        with patch('aimem.document_recall._embed_texts', side_effect=AssertionError('must stay offline')):
            status, [result], err = self.invoke('search', '验收会议在哪天？')
        self.assertEqual(status, 0, err)
        self.assertEqual(len(result['citations']), 3)
        hit = result['citations'][0]
        self.assertTrue(hit['locator'].startswith(str(file) + '#line:'))
        self.assertEqual(hit['source_sha256'], preview['sha256'])
        ident = hit['memory_id']
        self.assertEqual(self.invoke('search', '验收会议在哪天？', project='Beta')[1][0]['citations'], [])
        self.assertEqual(self.invoke('retract', ident, answer='yes\n', project='Beta')[0], 1)
        self.assertEqual(self.invoke('retract', ident, answer='yes\n')[0], 0)
        self.assertEqual(self.invoke('file', file, '--save', answer='yes\n')[0], 0)
        self.assertNotIn(ident, [x['memory_id'] for x in self.invoke('search', '验收会议在哪天？')[1][0]['citations']])

    def test_stale_file_and_directory_previews_do_not_write(self):
        file = self.docs / 'stale.txt'
        file.write_text('first', encoding='utf-8')
        for args in [('file', file, '--save'), ('directory', self.docs, '--apply')]:
            def change(_):
                file.write_bytes(file.read_bytes() + b' more')
                return True
            with patch.object(cli, '_confirm', side_effect=change):
                status, _, err = self.invoke(*args)
            self.assertEqual(status, 1)
            self.assertIn('after preview', err)
            self.assertEqual(list(self.store.iterdir()), [])

    def test_directory_initialization_changes_removals_and_retry(self):
        a, bad = self.docs / 'first.txt', self.docs / 'retry.md'
        a.write_text('验收会议在周三', encoding='utf-8')
        bad.write_bytes(bytes([255]))
        nested = self.docs / 'subfolder'
        nested.mkdir()
        (nested / 'ignored.txt').write_text('验收会议在周一', encoding='utf-8')
        status, [preview], _ = self.invoke('directory', self.docs)
        self.assertEqual(status, 0)
        self.assertFalse(self.db.exists())
        self.assertEqual([r['name'] for r in preview['additions']], ['first.txt', 'retry.md'])
        status, [_, done], _ = self.invoke('directory', self.docs, '--apply', answer='yes\n')
        self.assertEqual(status, 1)
        self.assertEqual([r['name'] for r in done['processed']], ['first.txt'])
        self.assertEqual([r['name'] for r in done['failures']], ['retry.md'])
        self.assertFalse((self.docs / cli.directory.MANIFEST_NAME).exists())
        self.assertEqual(len(self.invoke('search', '验收会议在哪天？')[1][0]['citations']), 1)
        bad.write_text('试运行在下个月启动', encoding='utf-8')
        a.write_text('验收会议在周四', encoding='utf-8')
        status, [preview, done], err = self.invoke('directory', self.docs, '--apply', answer='yes\n')
        self.assertEqual(status, 0, err)
        self.assertEqual([r['name'] for r in preview['changed']], ['first.txt'])
        self.assertEqual([r['name'] for r in preview['additions']], ['retry.md'])
        self.assertEqual(len(done['processed']), 2)
        with patch.object(cli, '_document', side_effect=AssertionError('unchanged must not parse')):
            status, [preview, done], err = self.invoke('directory', self.docs, '--apply', answer='yes\n')
        self.assertEqual(status, 0, err)
        self.assertEqual(preview['unchanged'], ['first.txt', 'retry.md'])
        self.assertEqual(done['processed'], [])
        a.unlink()
        status, [_, done], _ = self.invoke('directory', self.docs, '--apply', answer='yes\n')
        self.assertEqual(status, 0)
        self.assertEqual(done['removed'], ['first.txt'])
        hits = self.invoke('search', '验收会议在哪天？')[1][0]['citations']
        self.assertEqual(len(hits), 2)
        self.assertEqual(len({x['source_sha256'] for x in hits}), 2)

    def test_refuses_foreign_database_and_relative_source(self):
        self.db.write_bytes(self.main_bytes)
        status, _, err = self.invoke('search', 'schedule')
        self.assertEqual(status, 1)
        self.assertIn('Refusing an existing database', err)
        self.assertEqual(self.db.read_bytes(), self.main_bytes)
        self.assertEqual(self.invoke('file', 'relative.txt', scoped=False)[0], 1)
        status, _, _ = self.invoke('directory', self.docs, '--project', 'Alpha', '--store', self.docs, scoped=False)
        self.assertEqual(status, 1)

    def test_xlsx_window_limits_saved_cells(self):
        try:
            from openpyxl import Workbook
        except ImportError:
            self.skipTest('requires aimem[documents]')
        workbook = Workbook()
        workbook.active.title = 'Samples'
        workbook.active['B2'] = 'acceptance review Thursday'
        workbook.active['C3'] = 'acceptance review Friday'
        path = self.docs / 'sheet.xlsx'
        workbook.save(path)
        workbook.close()
        status, output, err = self.invoke('file', path, '--xlsx-window', 1, 2, 2, 2, 2, '--save', answer='yes\n')
        self.assertEqual(status, 0, err)
        self.assertEqual(output[0]['excerpts'], [{'locator': 'sheet:Samples!B2', 'quote': 'acceptance review Thursday'}])
        status, [found], err = self.invoke('search', 'acceptance review')
        self.assertEqual(status, 0, err)
        self.assertEqual([item['excerpt'] for item in found['citations']], ['acceptance review Thursday'])

    def test_refuses_hard_link_and_unowned_sidecar(self):
        os.link(self.main_db, self.db)
        self.assertEqual(self.invoke('search', 'schedule')[0], 1)
        self.db.unlink()
        sidecar = self.store / (cli.DB_NAME + '-journal')
        sidecar.write_bytes(b'placeholder')
        self.assertEqual(self.invoke('search', 'schedule')[0], 1)
        self.assertEqual(sidecar.read_bytes(), b'placeholder')
