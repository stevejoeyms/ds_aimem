"""One-shot local document panel protocol; the host owns authentication and tokens."""
from __future__ import annotations

from contextlib import nullcontext, redirect_stderr, redirect_stdout
from dataclasses import replace
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sys

from . import document_local_cli as cli

MAX_REQUEST_BYTES = 32 * 1024


class Rejected(Exception):
    """Only constant protocol codes belong in this exception."""


def require(condition, error='invalid_request'):
    if not condition:
        raise Rejected(error)


def text(value, limit):
    require(isinstance(value, str) and 1 <= len(value) <= limit and
            not any(ord(c) < 32 or 0xd800 <= ord(c) <= 0xdfff for c in value))
    return value


def local_path(value):
    value = text(value, 4096)
    require(not value.startswith(('//', '\\')), 'invalid_path')
    try:
        path = cli._path(Path(value))
    except ValueError:
        raise Rejected('invalid_path') from None
    if os.name == 'nt':
        import ctypes
        # Reject device/UNC paths and drive-letter paths mapped to network shares.
        require(re.fullmatch(r'[A-Za-z]:\\', path.anchor) is not None and
                not any(c in '<>"|?*' for c in value), 'invalid_path')
        require(ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(path.anchor)) in (2, 3, 5, 6),
                'invalid_path')
    return path


def root_path(path):
    try:
        return cli.directory._safe_root(path)
    except (OSError, ValueError):
        raise Rejected('invalid_path') from None


def arguments(request):
    require(isinstance(request, dict))
    action = request.get('action')
    require(isinstance(action, str))
    common = {'action', 'store', 'project'}
    if action == 'file':
        require({'action', 'path'} <= request.keys() <= common | {'path', 'xlsx_window'})
        require(('store' in request) == ('project' in request))
    else:
        field = {'directory': 'path', 'search': 'question', 'retract': 'candidate_id'}.get(action)
        require(field is not None and request.keys() == common | {field})
    path = local_path(request['path']) if 'path' in request else None
    store = local_path(request['store']) if 'store' in request else None
    project = text(request['project'], 100).strip() if store is not None else None
    require(store is None or bool(project))
    return action, path, store, project


def xlsx_window(request, path):
    if 'xlsx_window' not in request:
        return None
    value = request['xlsx_window']
    require(path.suffix.lower() == '.xlsx' and isinstance(value, list) and len(value) == 5 and
            all(type(n) is int for n in value))
    sheet, r1, c1, r2, c2 = value
    require(1 <= sheet <= 64 and 1 <= r1 <= r2 <= 1_048_576 and 1 <= c1 <= c2 <= 16_384)
    return tuple(value)


def directory_identity(path):
    info = root_path(path).stat()
    return info.st_dev, info.st_ino


def store_snapshot(store):
    identity = directory_identity(store)
    database, _ = cli._database(store)
    stamps = []
    for suffix in ('', '-journal', '-wal'):
        info = cli._ordinary(database.with_name(database.name + suffix))
        stamps.append(None if info is None else
                      (info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size, info.st_mtime_ns))
    return database, (identity, stamps)


def approval(request, proof, view, snapshot):
    # Snapshot proof is not an authorization credential: never accept it from UI.
    encoded = json.dumps(['aimem-document-panel/v1', request, view, snapshot], ensure_ascii=True,
                         separators=(',', ':'), sort_keys=True).encode('ascii')
    current = hashlib.sha256(encoded).hexdigest()
    if proof is None:
        return {'result': view, 'proof': current}
    require(hmac.compare_digest(current, proof), 'stale_preview')
    return None


def lock_for(store, proof):
    return cli.directory._directory_lock(root_path(store)) if proof is not None else nullcontext()


def file_action(request, proof, path, store, project):
    window = xlsx_window(request, path)
    require(proof is None or store is not None)
    with lock_for(store, proof):
        source_root = directory_identity(path.parent)
        document = cli._document(path, xlsx_window=window)
        points = cli._points(document)
        view = {'operation': 'file-preview', 'path': str(path), 'sha256': document.content_id,
                'excerpts': [{k: p[k] for k in ('locator', 'quote')} for p in points], 'saved': False}
        if window is not None:
            view['xlsx_window'] = window
        if store is None:
            return {'result': view}
        database, state = store_snapshot(store)
        view.update(project=project, store=str(database))
        reply = approval(request, proof, view, (source_root, state))
        if reply is not None:
            return reply
        require(directory_identity(path.parent) == source_root and store_snapshot(store)[1] == state,
                'stale_preview')
        require(hashlib.sha256(cli.read_selected(path.parent, path.name)).hexdigest() == document.content_id,
                'stale_preview')
        with cli._connect(store, 'rw', create=True) as conn:
            ids = cli._store_points(conn, document, points, project)
        return {'result': {'candidate_ids': ids, 'confirmed_decision': False}}


def directory_action(request, proof, root, store, project):
    root_path(root)
    root_path(store)
    require(store != root and root not in store.parents, 'invalid_path')
    with lock_for(store, proof):
        root_id = directory_identity(root)
        database, state = store_snapshot(store)
        with cli._connect(store) as conn:
            previous = cli._recorded(conn, project, root)
        snapshot = cli.directory._current_hashes(root)
        plan = cli.directory._build_plan(root, previous, snapshot)
        view = {**plan.as_dict(), 'project': project, 'store': str(database), 'retains_removed_evidence': True}
        reply = approval(request, proof, view, (root_id, state, previous, snapshot))
        if reply is not None:
            return reply
        ready, processed, failures = [], [], []
        for name, digest in (*plan.additions, *plan.changed):
            try:
                data = cli.read_selected(root, name)
            except (OSError, ValueError):
                raise Rejected('stale_preview') from None
            require(hashlib.sha256(data).hexdigest() == digest, 'stale_preview')
            try:
                doc = replace(cli.parse_document(name, data), label=str(root / name))
                ready.append((name, digest, replace(doc, units=()), cli._points(doc)))
            except Exception:
                failures.append({'name': name, 'error': 'file_unreadable'})
        # Re-check after parsing and before any rows change; verify untouched and
        # previously removed names too, not just the batch we parsed.
        if plan.additions or plan.changed or plan.removed:
            require(cli.directory._current_hashes(root) == snapshot, 'stale_preview')
        require(directory_identity(root) == root_id and store_snapshot(store)[1] == state,
                'stale_preview')
        if ready or plan.removed:
            with cli._connect(store, 'rw', create=True) as conn:
                for name, digest, doc, points in ready:
                    try:
                        ids = cli._store_points(conn, doc, points, project)
                    except cli.CliError:
                        failures.append({'name': name, 'error': 'capacity_reached'})
                        continue
                    with conn:
                        conn.execute('INSERT OR REPLACE INTO terminal_document_revision VALUES (?, ?, ?, ?)',
                                     (project, str(root), name, digest))
                    processed.append({'name': name, 'candidate_ids': ids})
                with conn:
                    conn.executemany('DELETE FROM terminal_document_revision WHERE project=? AND root=? AND name=?',
                                     ((project, str(root), n) for n in plan.removed))
        return {'result': {'applied': True, 'processed': processed, 'failures': failures,
                           'removed': list(plan.removed)}}


def search_action(request, proof, store, project):
    require(proof is None)
    question = text(request['question'], 240).strip()
    require(bool(question))
    root_path(store)
    with cli._connect(store) as conn:
        citations = [] if conn is None else cli.recall.search(conn, project, question)['citations'][:3]
        for item in citations:
            source = conn.execute('SELECT source_id FROM memory WHERE memory_id=?', (item['memory_id'],)).fetchone()
            if source is not None:
                item['source_sha256'] = source[0].rsplit(':', 1)[-1]
    return {'result': {'project': project, 'citations': citations, 'confirmed_decision': False}}


def retract_action(request, proof, store, project):
    ident = text(request['candidate_id'], 100)
    root_path(store)
    with lock_for(store, proof):
        database, state = store_snapshot(store)
        with cli._connect(store) as conn:
            excerpt = cli._candidate(conn, project, ident)
        require(excerpt is not None, 'candidate_not_found' if proof is None else 'stale_preview')
        view = {'operation': 'retract-preview', 'store': str(database), 'project': project,
                'candidate_id': ident, 'excerpt': excerpt}
        reply = approval(request, proof, view, state)
        if reply is not None:
            return reply
        require(store_snapshot(store)[1] == state, 'stale_preview')
        with cli._connect(store, 'rw') as conn:
            require(conn is not None and cli._candidate(conn, project, ident) == excerpt and
                    cli.recall.retract(conn, ident), 'stale_preview')
        return {'result': {'candidate_id': ident, 'retracted': True}}


def dispatch(request):
    proof = None
    require(isinstance(request, dict))
    if request.get('action') == 'commit':
        require(request.keys() == {'action', 'request', 'proof'})
        proof = request['proof']
        require(isinstance(proof, str) and re.fullmatch('[0-9a-f]{64}', proof))
        request = request['request']
    action, path, store, project = arguments(request)
    if action == 'file':
        return file_action(request, proof, path, store, project)
    if action == 'directory':
        return directory_action(request, proof, path, store, project)
    if action == 'search':
        return search_action(request, proof, store, project)
    return retract_action(request, proof, store, project)


def json_object(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def main(*, accept_request=True):
    """Read one bounded stdin JSON value and emit exactly one JSON line."""
    output = sys.stdout.buffer
    try:
        require(accept_request)
        wire = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1)
        require(len(wire) <= MAX_REQUEST_BYTES)
        try:
            request = json.loads(wire.decode('utf-8'), object_pairs_hook=json_object)
        except (ValueError, RecursionError):
            raise Rejected('invalid_request') from None
        # Parser warnings can contain local paths or excerpts. Do not pipe them
        # back to the host, or cache them in a diagnostic buffer.
        with open(os.devnull, 'w', encoding='utf-8') as sink, redirect_stdout(sink), redirect_stderr(sink):
            reply = dispatch(request)
    except Rejected as error:
        reply = {'error': error.args[0]}
    except (Exception, KeyboardInterrupt):
        reply = {'error': 'operation_failed'}
    try:
        output.write(json.dumps(reply, ensure_ascii=True, separators=(',', ':')).encode('ascii') + b'\n')
        output.flush()
    except (OSError, KeyboardInterrupt):
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main(accept_request=len(sys.argv) == 1))
