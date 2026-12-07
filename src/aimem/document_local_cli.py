"""Terminal-only retrieval of explicitly saved local document evidence."""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import sqlite3
import stat
import sys

from . import document_directory as directory
from . import document_recall as recall
from .db import init_db
from .document_local_worker import _plain, read_selected
from .document_once import MAX_POINTS, SOURCE, parse_document, store_points, validate_points
from .ledger import MemoryStore

DB_NAME = 'aimem-document-evidence.sqlite3'
_APPLICATION_ID = 0x414D4445  # AMDE; independent of the main and lab libraries.


class CliError(ValueError):
    """A diagnostic safe to display without exposing parser input."""


def _path(path: Path) -> Path:
    if not path.is_absolute() or path.anchor.startswith((chr(92), '//')) or '..' in path.parts:
        raise CliError('Use an explicit local absolute path without ..')
    if os.name == 'nt' and any(PureWindowsPath(part).is_reserved() or ':' in part or part.endswith((' ', '.'))
                               for part in path.parts[1:]):
        raise CliError('Device names, streams, and trailing spaces or dots are not accepted')
    return path


def _ordinary(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not _plain(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise CliError('Evidence database and sidecars must be regular files without links')
    return info


def _database(store):
    root = directory._safe_root(_path(store))
    path = root / DB_NAME
    info = _ordinary(path)
    for suffix in ('-journal', '-wal', '-shm'):
        sidecar = _ordinary(root / (DB_NAME + suffix))
        if sidecar is not None and info is None:
            raise CliError('Evidence database is missing but SQLite sidecars remain')
    if info is not None:
        fd = os.open(path, os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0))
        with os.fdopen(fd, 'rb') as handle:
            opened = os.fstat(handle.fileno())
            if not os.path.samestat(info, opened) or not _plain(opened) or opened.st_nlink != 1:
                raise CliError('Evidence database changed; retry')
            header = handle.read(72)
        if not header.startswith(b'SQLite format 3\x00') or header[68:72] != _APPLICATION_ID.to_bytes(4, 'big'):
            raise CliError('Refusing an existing database not created by the terminal evidence entry')
    return path, info is not None


@contextmanager
def _connect(store, mode='ro', *, create=False):
    path, exists = _database(store)
    if not exists:
        if not create:
            yield None
            return
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    with closing(sqlite3.connect(path.as_uri() + '?mode=' + mode, uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        if not exists:
            init_db(conn)
            with conn:
                conn.execute('CREATE TABLE terminal_document_revision('
                             'project TEXT, root TEXT, name TEXT, digest TEXT, '
                             'PRIMARY KEY(project, root, name))')
                conn.execute(f'PRAGMA application_id={_APPLICATION_ID}')
        elif conn.execute('PRAGMA application_id').fetchone()[0] != _APPLICATION_ID:
            raise CliError('Evidence database changed; retry')
        if mode == 'rw':
            conn.execute('PRAGMA foreign_keys=ON')
        yield conn


def _emit(data):
    # Escape terminal controls (including Unicode bidi controls) in untrusted excerpts.
    rendered = json.dumps(data, indent=2, ensure_ascii=False)
    rendered = re.sub(r'[\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069\ud800-\udfff]',
                      lambda hit: f'\\u{ord(hit[0]):04x}', rendered)
    try:
        rendered.encode(sys.stdout.encoding or 'utf-8')
    except UnicodeError:
        rendered = json.dumps(data, indent=2, ensure_ascii=True)
    print(rendered, flush=True)


def _confirm(action):
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise CliError('Confirmation needs an interactive terminal; no pipes or redirection')
    print(action + ' Type yes to confirm: ', file=sys.stderr, end='', flush=True)
    return sys.stdin.readline(16).rstrip('\r\n') == 'yes'


def _project(value):
    project = value.strip()
    if not 1 <= len(project) <= 100 or any(ord(c) < 32 for c in project):
        raise CliError('Use an explicit project name of 1–100 characters on one line')
    return project


def _document(path, *, digest=None, xlsx_window=None):
    data = read_selected(path.parent, path.name)
    if digest is not None and hashlib.sha256(data).hexdigest() != digest:
        raise CliError('A source changed after preview; rerun preview')
    return replace(parse_document(path.name, data, xlsx_window=xlsx_window), label=str(path))


def _points(doc):
    return validate_points(doc, {'content_id': doc.content_id, 'points': [
        {'locator': u.locator, 'quote': u.text[:240], 'summary': u.text[:240]}
        for u in doc.units[:MAX_POINTS]
    ]})


def _store_points(conn, doc, points, project):
    current = conn.execute('SELECT COUNT(*) FROM memory m JOIN memory_evidence me USING(memory_id) '
                           "WHERE m.project=? AND m.source_type=? AND m.status='candidate'",
                           (project, SOURCE)).fetchone()[0]
    if current + len(points) > recall.MAX_CANDIDATES:
        raise CliError('Evidence capacity reached; retract some candidates or use a separate project')
    return store_points(MemoryStore(conn), doc, points, project)


def _file(args):
    flags = (args.save, args.project is not None, args.store is not None)
    if any(flags) and not all(flags):
        raise CliError('Saving requires --save, --project and --store together')
    path = _path(args.path)
    window = tuple(args.xlsx_window) if args.xlsx_window is not None else None
    if window is not None and path.suffix.lower() != '.xlsx':
        raise CliError('--xlsx-window accepts only an XLSX file')
    doc = _document(path, xlsx_window=window)
    points = _points(doc)
    preview = {'operation': 'file-preview', 'path': str(path), 'sha256': doc.content_id,
               'excerpts': [{k: p[k] for k in ('locator', 'quote')} for p in points], 'saved': False}
    if window is not None:
        preview['xlsx_window'] = window
    if not args.save:
        _emit(preview)
        return 0
    project = _project(args.project)
    database, _ = _database(args.store)
    _emit({**preview, 'project': project, 'store': str(database)})
    if not _confirm('Save the displayed excerpts as retractable project candidates?'):
        return 2
    with directory._directory_lock(args.store):
        fresh = _document(path, digest=doc.content_id, xlsx_window=window)
        with _connect(args.store, 'rw', create=True) as conn:
            ids = _store_points(conn, fresh, points, project)
    _emit({'candidate_ids': ids, 'confirmed_decision': False})
    return 0


def _recorded(conn, project, root):
    return {} if conn is None else dict(conn.execute(
        'SELECT name, digest FROM terminal_document_revision WHERE project=? AND root=?', (project, str(root))))


def _directory(args):
    root = directory._safe_root(_path(args.path))
    store = directory._safe_root(_path(args.store))
    if store == root or root in store.parents:
        raise CliError('Select a dedicated evidence store outside the source directory')
    project = _project(args.project)
    database, _ = _database(store)
    with _connect(store) as conn:
        previous = _recorded(conn, project, root)
    snapshot = directory._current_hashes(root)
    plan = directory._build_plan(root, previous, snapshot)
    _emit({**plan.as_dict(), 'project': project, 'store': str(database), 'retains_removed_evidence': True})
    if not args.apply:
        return 0
    if not _confirm('Save excerpts of the listed additions and changes to this project?'):
        return 2
    processed, failures = [], []
    with directory._directory_lock(store):
        with _connect(store) as conn:
            if _recorded(conn, project, root) != previous or directory._current_hashes(root) != snapshot:
                raise CliError('Directory or index changed after preview; rerun preview')
        if not (plan.additions or plan.changed or plan.removed):
            _emit({'applied': True, 'processed': [], 'failures': [], 'removed': []})
            return 0
        with _connect(store, 'rw', create=True) as conn:
            for name, digest in (*plan.additions, *plan.changed):
                try:
                    doc = _document(root / name, digest=digest)
                    points = _points(doc)
                except CliError as exc:
                    failures.append({'name': name, 'error': str(exc)})
                    continue
                except Exception:  # Parser-specific failures are per-file and never printed verbatim.
                    failures.append({'name': name, 'error': 'Unsupported or unreadable document; retry after correcting it'})
                    continue
                try:
                    ids = _store_points(conn, doc, points, project)
                except CliError as exc:
                    failures.append({'name': name, 'error': str(exc)})
                    continue
                # Save evidence first. If interrupted before updating the revision,
                # the next apply retries the same idempotent revision and source.
                with conn:
                    conn.execute('INSERT OR REPLACE INTO terminal_document_revision VALUES (?, ?, ?, ?)',
                                 (project, str(root), name, digest))
                processed.append({'name': name, 'candidate_ids': ids})
            with conn:
                conn.executemany('DELETE FROM terminal_document_revision WHERE project=? AND root=? AND name=?',
                                 ((project, str(root), name) for name in plan.removed))
    _emit({'applied': True, 'processed': processed, 'failures': failures, 'removed': list(plan.removed)})
    return 1 if failures else 0


def _search(args):
    project, question = _project(args.project), args.question.strip()
    if not 1 <= len(question) <= 240:
        raise CliError('Supply a search question of up to 240 characters')
    with _connect(args.store) as conn:
        citations = [] if conn is None else recall.search(conn, project, question)['citations']
        for item in citations:
            source, = conn.execute('SELECT source_id FROM memory WHERE memory_id=?',
                                   (item['memory_id'],)).fetchone()
            item['source_sha256'] = source.rsplit(':', 1)[-1]
    _emit({'project': project, 'citations': citations[:3], 'confirmed_decision': False})
    return 0


def _candidate(conn, project, ident):
    if conn is None:
        return None
    row = conn.execute("SELECT value FROM memory WHERE memory_id=? AND project=? AND scope=? "
                       "AND source_type=? AND predicate='document_note' AND status='candidate'",
                       (ident, project, f'project:{project}', SOURCE)).fetchone()
    return None if row is None else row[0]


def _retract(args):
    project, ident = _project(args.project), args.candidate_id
    if not 1 <= len(ident) <= 100:
        raise CliError('Supply one candidate ID')
    database, _ = _database(args.store)
    with _connect(args.store) as conn:
        current = _candidate(conn, project, ident)
    if current is None:
        raise CliError('Candidate not found in this project')
    _emit({'operation': 'retract-preview', 'store': str(database), 'project': project,
           'candidate_id': ident, 'excerpt': current})
    if not _confirm('Retract this candidate from search?'):
        return 2
    with directory._directory_lock(args.store), _connect(args.store, 'rw') as conn:
        if _candidate(conn, project, ident) != current or not recall.retract(conn, ident):
            raise CliError('Candidate changed or was already retracted')
    _emit({'candidate_id': ident, 'retracted': True})
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest='command', required=True)
    file = commands.add_parser('file', help='preview one document or confirm saving its excerpts', allow_abbrev=False)
    file.add_argument('path', type=Path)
    file.add_argument('--save', action='store_true')
    file.add_argument('--xlsx-window', type=int, nargs=5, metavar=('SHEET', 'R1', 'C1', 'R2', 'C2'),
                      help='XLSX only: one-based visible sheet ordinal and inclusive row/column bounds')
    folder = commands.add_parser('directory', help='preview or confirm project directory changes', allow_abbrev=False)
    folder.add_argument('path', type=Path)
    folder.add_argument('--apply', action='store_true')
    search = commands.add_parser('search', help='find up to three cited excerpts', allow_abbrev=False)
    search.add_argument('question')
    retract = commands.add_parser('retract', help='confirm withdrawing one project candidate', allow_abbrev=False)
    retract.add_argument('candidate_id')
    for command in (file, folder, search, retract):
        command.add_argument('--project', required=command is not file)
        command.add_argument('--store', type=Path, required=command is not file,
                             help='existing dedicated local directory, as an absolute path')
    args = parser.parse_args(argv)
    try:
        return {'file': _file, 'directory': _directory, 'search': _search, 'retract': _retract}[args.command](args)
    except CliError as exc:
        print(f'Not completed: {exc}', file=sys.stderr)
    except KeyboardInterrupt:
        print('Cancelled; if a write started, preview again to check its state.', file=sys.stderr)
        return 2
    except Exception:  # Parser diagnostics can contain private source content and paths.
        print('Not completed. Check the selected local paths, document formats and optional dependencies.', file=sys.stderr)
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
