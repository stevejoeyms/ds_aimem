"""Read one explicitly selected file in a trusted local document directory."""
from __future__ import annotations

import argparse
from contextlib import closing
import json
import os
from pathlib import Path, PureWindowsPath
import stat
import sqlite3
import sys

from .db import init_db
from .document_once import MAX_BYTES, MAX_POINTS, SOURCE, parse_document, store_points, validate_points
from .ledger import MemoryStore
from .document_recall import retract, search

EXTENSIONS = {'.md', '.txt', '.docx', '.pdf', '.xlsx'}


def _plain(info: os.stat_result) -> bool:
    return not stat.S_ISLNK(info.st_mode) and not (
        getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def read_selected(root: Path, name: str) -> bytes:
    """Read bounded bytes of a direct child of an owner-managed directory."""
    if (not root.is_absolute() or root.anchor.startswith('\\') or not name
            or len(name) > 180 or name.endswith((' ', '.'))
            or any(c in '<>:"/\\|?*' or ord(c) < 32 for c in name)
            or getattr(os.path, 'isreserved', lambda value: PureWindowsPath(value).is_reserved())(name)
            or Path(name).suffix.lower() not in EXTENSIONS):
        raise ValueError('Select one supported file name')
    for directory in (*reversed(root.parents), root):
        info = directory.lstat()
        if not _plain(info) or not stat.S_ISDIR(info.st_mode):
            raise ValueError('Expected a local directory without links')
    path = root / name
    expected = path.lstat()
    if not _plain(expected) or not stat.S_ISREG(expected.st_mode) or expected.st_nlink != 1:
        raise ValueError('Expected a regular file without links')
    if expected.st_size > MAX_BYTES:
        raise ValueError('File exceeds the analysis limit')
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_BINARY', 0)
                 | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0))
    with os.fdopen(fd, 'rb') as handle:
        opened = os.fstat(handle.fileno())
        if (not os.path.samestat(expected, opened) or not _plain(opened)
                or not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1):
            raise ValueError('File changed during selection')
        data = handle.read(MAX_BYTES + 1)
        final = os.fstat(handle.fileno())
        if (opened.st_mtime_ns, opened.st_size) != (final.st_mtime_ns, final.st_size):
            raise ValueError('File changed during analysis')
    if len(data) > MAX_BYTES:
        raise ValueError('File exceeds the analysis limit')
    return data


def analyze(root: Path, name: str) -> dict:
    """Parse one selected file and return bounded verbatim excerpts."""
    doc = parse_document(name, read_selected(root, name))
    return {'document': doc.label, 'content_id': doc.content_id, 'unit_count': len(doc.units),
            'excerpts': [{'locator': u.locator, 'quote': u.text[:240]} for u in doc.units[:MAX_POINTS]],
            'saved': False}


def memory(root: Path, request: dict) -> dict:
    """Apply an explicit mutation to the synthetic profile ledger only."""
    if root.name != 'synthetic-documents' or not root.parent.name.startswith('.aimem-lab-'):
        raise ValueError('Expected a synthetic document lab')
    for directory in (*reversed(root.parents), root):
        info = directory.lstat()
        if not _plain(info) or not stat.S_ISDIR(info.st_mode):
            raise ValueError('Expected a local directory without links')
    db = root.parent / 'document-digest-lab.sqlite3'
    if db.exists() or db.is_symlink():
        info = db.lstat()
        if not _plain(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError('Expected an ordinary local ledger')
    operation = request.get('operation')
    if operation == 'search':
        project, question = request.get('project'), request.get('question')
        if not db.exists():
            return {'citations': [], 'embedding': 'off'}
        with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True)) as conn:
            return search(conn, project, question)
    if operation == 'save':
        project = request.get('project')
        if not isinstance(project, str) or not project.strip() or len(project) > 100:
            raise ValueError('Select one project')
        name = request.get('name')
        if not isinstance(name, str):
            raise ValueError('Select one file')
        doc = parse_document(name, read_selected(root, name))
        points = validate_points(doc, {'content_id': request.get('content_id'), 'points': [
            {'locator': u.locator, 'quote': u.text[:240], 'summary': u.text[:240]}
            for u in doc.units[:MAX_POINTS]
        ]})
        with closing(sqlite3.connect(db)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute('PRAGMA foreign_keys=ON')
            init_db(conn)
            return {'memory_ids': store_points(MemoryStore(conn), doc, points, project)}
    if operation == 'retract':
        ident = request.get('memory_id')
        if not isinstance(ident, str) or not ident or len(ident) > 100:
            raise ValueError('Select one candidate')
        with closing(sqlite3.connect(db.as_uri() + '?mode=rw', uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            return {'retracted': retract(conn, ident)}
    raise ValueError('Unknown operation')


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path, help='Host-configured local directory')
    args = parser.parse_args()
    try:
        request = sys.stdin.buffer.read(4097)
        if len(request) > 4096:
            raise ValueError('Selection is too large')
        name = json.loads(request)
        if isinstance(name, str):
            output = analyze(args.root, name)
        elif isinstance(name, dict):
            output = memory(args.root, name)
        else:
            raise ValueError('Expected a file name or ledger operation')
        sys.stdout.buffer.write((json.dumps(output, ensure_ascii=False) + '\n').encode('utf-8'))
    except Exception:
        # Parser errors can contain selected text or a private absolute path.
        print('Selected local file could not be parsed', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
