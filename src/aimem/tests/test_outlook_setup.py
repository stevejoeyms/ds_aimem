import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from aimem.email.local_setup import check_grant, revoke_folders, select_folders
from aimem.email.outlook_com import OutlookCOMBackend
from aimem.tests.test_outlook_mailitem import InlineSta


class Folder:
    def __init__(self, name, *children):
        self.Name = name
        self.Folders = children
        self.EntryID = name
        self.StoreID = 'fixture-store'

    @property
    def Items(self):
        raise AssertionError('setup must not inspect messages')


class OutlookSetupTest(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name) / 'config.json'
        self.original = b'{"email":{"sync_folder":"Legacy","sync_enabled":false},"unknown":42}'
        self.path.write_bytes(self.original)

    def backend(self):
        backend = OutlookCOMBackend(InlineSta())
        backend._ns = SimpleNamespace(Folders=[Folder('Account', Folder('Projects', Folder('Archive')), Folder('Finance'))])
        return backend

    def test_browse_only_one_level(self):
        backend = self.backend()
        self.assertEqual(backend.folder_children(), {'paths': ['Account'], 'truncated': False})
        self.assertEqual(backend.folder_children('Account')['paths'], ['Account/Finance', 'Account/Projects'])
        self.assertEqual(backend.folder_children('Account/Projects')['paths'], ['Account/Projects/Archive'])
        self.assertTrue(backend.folder_children('Account', limit=1)['truncated'])
        with self.assertRaises(ValueError):
            backend.folder_children('Account/*')
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_check_is_read_only_and_resolves_only_bound_paths(self):
        self.assertEqual(check_grant(self.path)['status'], 'disabled')
        self.assertEqual(check_grant(self.path.with_name('absent'))['status'], 'not_configured')
        projects, finance = 'Account/Projects', 'Account/Finance'
        select_folders(self.path, [projects, finance], None, self.backend)
        saved = json.loads(self.path.read_bytes())
        self.assertEqual(check_grant(self.path)['folders'], [
            {'path': projects, 'status': 'bound'}, {'path': finance, 'status': 'bound'}])
        saved['email']['plugin_outlook_identities'].pop(finance)
        self.path.write_text(json.dumps(saved), encoding='utf-8')
        original = self.path.read_bytes()
        calls = []

        class Backend:
            def folder_identity(self, path):
                calls.append(path)
                return ('fixture-store', 'replacement')

            def close(self):
                calls.append('closed')

        self.assertEqual(check_grant(self.path, Backend), {'status': 'needs_attention',
            'mode': 'recent_only', 'folders': [{'path': projects, 'status': 'identity_changed'},
                                                {'path': finance, 'status': 'invalid_binding'}]})
        self.assertEqual(calls, [projects, 'closed'])
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_check_progress_only_reads_committed_checkpoint_for_current_grant(self):
        import sqlite3
        from contextlib import closing
        from datetime import datetime, timedelta, timezone
        from aimem.email.progress import advance, plan, plan_recheck

        folder = 'Account/Projects'
        floor = datetime(2026, 11, 1, tzinfo=timezone.utc)
        select_folders(self.path, [folder], floor.isoformat(), self.backend)
        db_path = self.path.with_name('memory.db')
        def progress():
            return check_grant(self.path, show_progress=True)['folders'][0]['progress']

        self.assertEqual(progress(), {'status': 'not_started'})
        self.assertFalse(db_path.exists())
        with closing(sqlite3.connect(db_path)) as writer:
            now = floor + timedelta(days=2)
            key, window = plan(writer, folder=folder, store_id='fixture-store',
                               folder_id='Projects', history_from=floor, now=now)
            writer.commit()
            self.assertTrue(advance(writer, key, window, complete=True))
            self.assertEqual(progress()['covered_to_utc'], floor.isoformat())
            writer.commit()
            plan_recheck(writer, key, history_from=floor, now=now)
            writer.commit()
        config_before, db_before = self.path.read_bytes(), db_path.read_bytes()
        self.assertEqual(progress(), {'status': 'checkpoint_saved',
            'covered_to_utc': window.end.isoformat(), 'recheck_pending': True})
        self.assertEqual((self.path.read_bytes(), db_path.read_bytes()), (config_before, db_before))
        data = json.loads(config_before)
        data['email']['plugin_outlook_identities'][folder][1] = 'replacement'
        self.path.write_text(json.dumps(data), encoding='utf-8')
        self.assertEqual(progress(), {'status': 'not_started'})
        data = json.loads(config_before)
        data['email']['plugin_outlook_history_from'] = (floor + timedelta(minutes=1)).isoformat()
        self.path.write_text(json.dumps(data), encoding='utf-8')
        self.assertEqual(progress(), {'status': 'not_started'})

    def test_check_bad_date_and_legacy_grants_do_not_connect(self):
        def forbidden():
            self.fail('must not connect')

        data = {'email': {'plugin_outlook_enabled': True, 'plugin_outlook_folder': 'Account/Projects'}}
        self.path.write_text(json.dumps(data), encoding='utf-8')
        self.assertEqual(check_grant(self.path, forbidden)['folders'][0]['status'], 'legacy_unbound')
        data['email']['plugin_outlook_history_from'] = '2026-11-01T00:00:00'
        self.path.write_text(json.dumps(data), encoding='utf-8')
        self.assertEqual(check_grant(self.path, forbidden)['status'], 'invalid_history_start')

    def test_select_updates_plugin_only(self):
        report = select_folders(self.path, ['Account/Projects', 'Account/Finance', 'Account/Projects'],
                                '2026-11-01T00:00:00+08:00', self.backend)
        self.assertEqual(report, {'status': 'configured', 'folders': 2, 'mode': 'backfill'})
        data = json.loads(self.path.read_bytes())
        self.assertEqual(data['unknown'], 42)
        self.assertEqual(data['email']['sync_folder'], 'Legacy')
        self.assertFalse(data['email']['sync_enabled'])
        self.assertEqual(data['email']['plugin_outlook_folders'], ['Account/Projects', 'Account/Finance'])
        self.assertTrue(data['email']['plugin_outlook_enabled'])
        self.assertEqual(data['email']['plugin_outlook_identities'], {
            'Account/Projects': ['fixture-store', 'Projects'],
            'Account/Finance': ['fixture-store', 'Finance'],
        })
        select_folders(self.path, ['Account/Projects'], None, self.backend)
        self.assertNotIn('plugin_outlook_history_from', json.loads(self.path.read_bytes())['email'])
        self.assertFalse(self.path.with_name('memory.db').exists())

    def test_replaced_folder_never_scans_in_either_mode(self):
        from contextlib import closing
        from aimem.config import Config
        from aimem.db import connect, init_db
        from aimem.ledger import MemoryStore
        from aimem.scheduler import _sync_email

        path = 'Account/Projects'
        for start in (None, '2026-11-01T00:00:00+08:00'):
            select_folders(self.path, [path], start, self.backend)
            email = json.loads(self.path.read_bytes())['email']
            cfg = Config(home=self.path.parent, email={**email, 'sync_enabled': True, 'scoped_folders': [path]})
            with closing(connect(cfg.db_path)) as db:
                init_db(db)
                def replaced():
                    backend = self.backend()
                    backend._ns.Folders[0].Folders[0].EntryID = 'replacement'
                    return backend
                result = _sync_email(cfg, MemoryStore(db), replaced)
                self.assertEqual((result['status'], result['folders_failed'], result['new']), ('failed', 1, 0))
                self.assertEqual(result['folders_identity_changed'], 1)
                self.assertEqual(result['folders_binding_invalid'], 0)
                self.assertFalse(db.execute('SELECT 1 FROM evidence').fetchone())
                self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='outlook_progress'").fetchone())

    def test_identity_failure_is_counted_once_and_other_folder_continues(self):
        from contextlib import closing
        from aimem.config import Config
        from aimem.db import connect, init_db
        from aimem.email.backend import EmailHit, FolderIdentityChanged, RecentEmailScan
        from aimem.ledger import MemoryStore
        from aimem.scheduler import _sync_email

        gone, invalid, ok = 'Account/Gone', 'Account/Invalid', 'Account/Valid'
        identity = ('store', 'folder')
        calls = []

        class Backend:
            def folder_identity(self, folder):
                return identity

            def recent_with_report(self, *, folder, strict_window, expected_identity, **kwargs):
                calls.append(('scan', folder))
                assert strict_window and expected_identity == identity
                return RecentEmailScan([EmailHit('first'), EmailHit('second')] if folder == gone else [])

            def read_in_folder(self, entry, folder, **kwargs):
                calls.append(('read', entry))
                raise FolderIdentityChanged('private account detail')

            def close(self):
                pass

        cfg = Config(home=self.path.parent, email={'sync_enabled': True, 'scoped_folders': [gone, invalid, ok],
                     'plugin_outlook_identities': {gone: identity, ok: identity}})
        with closing(connect(cfg.db_path)) as db:
            init_db(db)
            report = _sync_email(cfg, MemoryStore(db), Backend)
        self.assertEqual((report['status'], report['errors'], report['folders_failed']), ('partial', 2, 2))
        self.assertEqual((report['folders_identity_changed'], report['folders_binding_invalid']), (1, 1))
        self.assertEqual(calls, [('scan', gone), ('read', 'first'), ('scan', ok)])
        self.assertNotIn('Account/', str(report))
        self.assertNotIn('private account detail', str(report))

    def test_revoke_clears_grants_and_preserves_legacy_settings(self):
        select_folders(self.path, ['Account/Projects'], '2026-11-01T00:00:00+08:00', self.backend)
        expected = json.loads(self.original)
        expected['email']['plugin_outlook_enabled'] = False
        for _ in range(2):
            self.assertEqual(revoke_folders(self.path), {'status': 'revoked', 'outlook_sync': False})
            self.assertEqual(json.loads(self.path.read_bytes()), expected)

    def test_rejects_entire_selection_without_overwriting(self):
        for folders, start in ((['Account/Projects', 'Account/Absent'], None), (['Account/*'], None),
                               (['Account/Projects'] * 21, None), (['Account/Projects'], '2026-11-01'),
                               (['Account/Projects'], '2026-11-01T00:00:15+08:00')):
            with self.subTest(folders=folders, start=start), self.assertRaises(ValueError):
                select_folders(self.path, folders, start, self.backend)
            self.assertEqual(self.path.read_bytes(), self.original)
        self.path.write_text('@bad JSON', encoding='utf-8')
        with self.assertRaises(ValueError):
            select_folders(self.path, ['Account/Projects'], None, self.backend)
        self.assertEqual(self.path.read_text(encoding='utf-8'), '@bad JSON')
