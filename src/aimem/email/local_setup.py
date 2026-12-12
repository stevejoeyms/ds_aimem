"""Local-only Outlook folder browser and plugin grant editor; never reads mail."""
import json
import os
import sqlite3
from contextlib import closing
import sys
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

from ..config import Config
from ..sync_lock import SyncBusy, file_lock, sync_lock
from .scope import exact_folder_path, valid_folder_identity


def add_commands(sub):
    outlook = sub.add_parser('outlook', help='本地浏览并设置 DSH 插件的 Outlook 文件夹')
    add_actions(outlook)


def add_actions(outlook):
    commands = outlook.add_subparsers(dest='outlook_action', required=True)
    browse = commands.add_parser('browse', help='仅列出一层账户或文件夹名称，不读取邮件')
    browse.add_argument('--parent')
    select = commands.add_parser('select', help='核验并替换插件的精确授权目录（不启动同步）')
    select.add_argument('--folder', action='append', required=True)
    starts = select.add_mutually_exclusive_group(required=True)
    starts.add_argument('--history-from', help='带偏移的 ISO 时间，分钟对齐')
    starts.add_argument('--recent-only', action='store_true')
    check = commands.add_parser('check', help='检查本地 Outlook 授权，不读取邮件或修改配置')
    check.add_argument('--progress', action='store_true', help='只读显示当前绑定的已保存同步断点')
    check.add_argument('--resolve', action='store_true', help='仅在 Outlook 核对已授权目录的身份')
    commands.add_parser('revoke', help='撤销插件的全部 Outlook 目录授权，保留已入库证据')


def check_grant(path, backend_factory=None, *, show_progress=False):
    """Check saved configuration, optionally resolving only its exact folders."""
    path = Path(path)
    history_from = None
    try:
        _, data = _read_config(path)
    except FileNotFoundError:
        return {'status': 'not_configured', 'folders': []}
    email = data.get('email', {})
    if email.get('plugin_outlook_enabled') is not True:
        return {'status': 'disabled', 'folders': []}
    paths = email.get('plugin_outlook_folders', [email.get('plugin_outlook_folder')])
    if not isinstance(paths, list) or not 1 <= len(paths) <= 20 or not all(map(exact_folder_path, paths)):
        return {'status': 'invalid_selection', 'folders': []}
    if 'plugin_outlook_history_from' in email:
        try:
            history_from = _history_start(email['plugin_outlook_history_from'])
        except (TypeError, ValueError):
            return {'status': 'invalid_history_start', 'folders': []}
    rows = []
    backend = None
    bindings = email.get('plugin_outlook_identities')
    try:
        for folder in dict.fromkeys(paths):
            identity = bindings.get(folder) if isinstance(bindings, dict) else None
            status = 'legacy_unbound'
            if 'plugin_outlook_identities' in email:
                status = 'bound' if valid_folder_identity(identity) else 'invalid_binding'
            if backend_factory is not None and status == 'bound':
                try:
                    if backend is None:
                        backend = backend_factory()
                    actual = backend.folder_identity(folder)
                    status = 'verified' if actual == tuple(identity) else 'identity_changed'
                except Exception:
                    status = 'unavailable'
            rows.append({'path': folder, 'status': status})
    finally:
        if backend is not None:
            backend.close()
    if show_progress and history_from is not None:
        _add_progress(rows, bindings, history_from, data.get('db_path') or path.parent / 'memory.db')
    return {'status': 'needs_attention' if any(r['status'] not in ('bound', 'verified') for r in rows) else 'ok',
            'mode': 'backfill' if 'plugin_outlook_history_from' in email else 'recent_only', 'folders': rows}


def _add_progress(rows, bindings, history_from, db_path):
    from .progress import saved_progress

    eligible = [row for row in rows if row['status'] in ('bound', 'verified')]
    if not eligible:
        return
    path = Path(db_path).expanduser().resolve()
    if not path.is_file():
        for row in eligible:
            row['progress'] = {'status': 'not_started'}
        return
    try:
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=1)) as conn:
            conn.execute('BEGIN')
            for row in eligible:
                try:
                    row['progress'] = saved_progress(conn, folder=row['path'],
                        identity=bindings[row['path']], history_from=datetime.fromisoformat(history_from))
                except (TypeError, ValueError):
                    row['progress'] = {'status': 'invalid_checkpoint'}
    except sqlite3.Error:
        for row in eligible:
            row['progress'] = {'status': 'unavailable'}


def _history_start(value):
    start = datetime.fromisoformat(value)
    if start.utcoffset() is None or start.second or start.microsecond:
        raise ValueError('History start must have an offset and align to a minute')
    return start.isoformat()


def select_folders(path, folders, history_from, backend_factory):
    if not 1 <= len(folders) <= 20 or not all(map(exact_folder_path, folders)):
        raise ValueError('Expected 1–20 exact account-qualified paths')
    if history_from is not None:
        history_from = _history_start(history_from)
    folders = list(dict.fromkeys(folders))
    path = Path(path)
    original, data = _read_config(path)
    backend = backend_factory()
    identities = {}
    try:
        for folder in folders:
            identity = backend.folder_identity(folder)
            if not valid_folder_identity(identity):
                raise ValueError('Invalid Outlook folder identity')
            identities[folder] = list(identity)
    finally:
        backend.close()
    email = data.setdefault('email', {})
    # An explicit grant replaces any older absolute or per-folder history intent.
    for key in ('history', 'folder_plans', 'plugin_outlook_recent_days'):
        email.pop(key, None)
    email['plugin_outlook_folders'] = folders
    email['plugin_outlook_identities'] = identities
    email['plugin_outlook_enabled'] = True
    email.pop('plugin_outlook_folder', None)
    if history_from is None:
        email.pop('plugin_outlook_history_from', None)
    else:
        email['plugin_outlook_history_from'] = history_from
    _replace_config(path, original, data)
    return {'status': 'configured', 'folders': len(folders),
            'mode': 'backfill' if history_from else 'recent_only'}


def revoke_folders(path):
    """Remove both grant forms, leaving existing evidence and legacy settings alone."""
    path = Path(path)
    original, data = _read_config(path)
    email = data.setdefault('email', {})
    email['plugin_outlook_enabled'] = False
    for key in ('plugin_outlook_folders', 'plugin_outlook_folder', 'plugin_outlook_history_from',
                'plugin_outlook_identities', 'history', 'folder_plans', 'plugin_outlook_recent_days'):
        email.pop(key, None)
    _replace_config(path, original, data)
    return {'status': 'revoked', 'outlook_sync': False}


def _read_config(path):
    original = path.read_bytes()  # Require an existing config; never initialize defaults here.
    data = json.loads(original.decode('utf-8'))
    if not isinstance(data, dict) or not isinstance(data.get('email', {}), dict):
        raise ValueError('Invalid local configuration')
    return original, data


def _replace_config(path, original, data):
    staged = None
    try:
        with NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as out:
            staged = Path(out.name)
            json.dump(data, out, ensure_ascii=False, indent=2)
            out.write('\n')
        if path.read_bytes() != original:
            raise RuntimeError('Configuration changed; retry')
        os.replace(staged, path)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)


def run_command(args):
    from .outlook_com import OutlookCOMBackend

    try:
        if args.outlook_action == 'check':
            report = check_grant(Config().home / 'config.json', OutlookCOMBackend if args.resolve else None,
                                 show_progress=args.progress)
        elif args.outlook_action == 'browse':
            backend = OutlookCOMBackend()
            try:
                report = backend.folder_children(args.parent)
            finally:
                backend.close()
        else:
            home = Config().home
            with file_lock(home / 'dsh-plugin.lock'):
                cfg = Config.load()
                with sync_lock(cfg.db_path):
                    path = home / 'config.json'
                    if args.outlook_action == 'revoke':
                        report = revoke_folders(path)
                    else:
                        report = select_folders(path, args.folder, args.history_from, OutlookCOMBackend)
        print(json.dumps(report, ensure_ascii=False))
        return 2 if report.get('status') in {'invalid_selection', 'invalid_history_start', 'needs_attention'} else 0
    except SyncBusy:
        print('Outlook setup: maintenance busy; retry later', file=sys.stderr)
        return 75
    except Exception as exc:
        print(f'Outlook setup failed ({type(exc).__name__}); check paths, date and classic Outlook', file=sys.stderr)
        return 2
