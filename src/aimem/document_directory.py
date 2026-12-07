"""Preview and apply bounded local directory changes without project writes."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import time
from typing import Iterable

from .document_local_worker import EXTENSIONS, read_selected
from .document_once import parse_document

MAX_FILES = 500
MAX_MANIFEST_BYTES = 2 * 1024 * 1024
MANIFEST_NAME = ".aimem-document-directory.json"
MANIFEST_VERSION = 1


@dataclass(frozen=True)
class Plan:
    """An immutable preview of local directory changes."""
    root: str
    additions: tuple[tuple[str, str], ...]
    changed: tuple[tuple[str, str], ...]
    unchanged: tuple[str, ...]
    removed: tuple[str, ...]

    def as_dict(self) -> dict:
        return {"root": self.root, "additions": [dict(name=n, sha256=h) for n, h in self.additions],
                "changed": [dict(name=n, sha256=h) for n, h in self.changed],
                "unchanged": list(self.unchanged), "removed": list(self.removed), "applied": False}


def _safe_root(root: Path) -> Path:
    if not root.is_absolute() or root.anchor.startswith("\\"):
        raise ValueError("Root must be an absolute local directory")
    for directory in (*reversed(root.parents), root):
        info = directory.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0) or not stat.S_ISDIR(info.st_mode):
            raise ValueError("Expected a local directory without links")
    return root


@contextmanager
def _directory_lock(root: Path):
    """Serialize cooperating manifest writers with an exclusive lock file."""
    lock = root / (MANIFEST_NAME + ".lock")
    deadline = time.monotonic() + 10
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600)
            break
        except FileExistsError:
            if time.monotonic() >= deadline:
                raise ValueError("Directory manifest is locked by another writer")
            time.sleep(0.05)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as handle:
            handle.write(f"{os.getpid()}\n")
            handle.flush()
            os.fsync(handle.fileno())
        yield
    finally:
        lock.unlink(missing_ok=True)


def _manifest_path(root: Path) -> Path:
    return root / MANIFEST_NAME


def _read_manifest(root: Path) -> dict[str, str]:
    path = _manifest_path(root)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return {}
    if (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
            or not stat.S_ISREG(info.st_mode) or info.st_size > MAX_MANIFEST_BYTES):
        raise ValueError("Manifest must be a small regular local file")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("version") != MANIFEST_VERSION or data.get("root") != str(root) or not isinstance(data.get("files"), dict):
        raise ValueError("Directory manifest is invalid or belongs to another root")
    files = data["files"]
    if len(files) > MAX_FILES or any(not isinstance(n, str) or not isinstance(h, str) or len(h) != 64 or any(c not in "0123456789abcdef" for c in h) for n, h in files.items()):
        raise ValueError("Directory manifest entries are invalid")
    return dict(files)


def _names(root: Path) -> list[str]:
    names = []
    with os.scandir(root) as entries:
        for count, entry in enumerate(entries, 1):
            if count > 2000:
                raise ValueError('Directory contains too many entries; select a smaller directory')
            if entry.name.startswith('.') or Path(entry.name).suffix.lower() not in EXTENSIONS:
                continue
            info = entry.stat(follow_symlinks=False)
            if stat.S_ISREG(info.st_mode):
                names.append(entry.name)
                if len(names) > MAX_FILES:
                    raise ValueError(f'Directory contains more than {MAX_FILES} supported files')
    return sorted(names)

def _current_hashes(root: Path) -> dict[str, str]:
    hashes = {}
    for name in _names(root):
        hashes[name] = hashlib.sha256(read_selected(root, name)).hexdigest()
    return hashes


def _build_plan(root: Path, old: dict[str, str], current: dict[str, str]) -> Plan:
    additions = tuple((n, current[n]) for n in sorted(current.keys() - old.keys()))
    changed = tuple((n, current[n]) for n in sorted(current.keys() & old.keys()) if current[n] != old[n])
    unchanged = tuple(sorted(n for n in current.keys() & old.keys() if current[n] == old[n]))
    removed = tuple(sorted(old.keys() - current.keys()))
    return Plan(str(root), additions, changed, unchanged, removed)


def preview(root: Path) -> Plan:
    """Hash supported direct children only; do not parse unchanged documents."""
    root = _safe_root(root)
    return _build_plan(root, _read_manifest(root), _current_hashes(root))


def _write_manifest(root: Path, files: dict[str, str]) -> None:
    target = _manifest_path(root)
    temporary = root / (MANIFEST_NAME + ".tmp")
    payload = json.dumps({"version": MANIFEST_VERSION, "root": str(root), "files": files}, ensure_ascii=False, sort_keys=True) + "\n"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def apply(plan: Plan, root: Path) -> dict:
    """Lock, re-preview, parse changed documents, and commit successes only."""
    root = _safe_root(root)
    if str(root) != plan.root:
        raise ValueError("Plan root does not match selected root")
    with _directory_lock(root):
        previous = _read_manifest(root)
        fresh = _build_plan(root, previous, _current_hashes(root))
        if fresh != plan:
            raise ValueError("Directory changed after preview; preview again")
        successful = {}
        failures = []
        excerpts_by_name = {}
        for name, digest in (*plan.additions, *plan.changed):
            try:
                document = parse_document(name, read_selected(root, name))
                if document.content_id != digest:
                    raise ValueError("file changed during parse")
                successful[name] = digest
                excerpts_by_name[name] = [{"locator": unit.locator, "quote": unit.text[:240]} for unit in document.units[:8]]
            except Exception:
                failures.append({"name": name, "error": "Selected local file could not be parsed; retry after correcting it"})
        next_files = {**{n: h for n, h in previous.items() if n in plan.unchanged}, **successful}
        # Failed changed/addition files retain their previous digest, if any, so they remain retryable.
        for failure in failures:
            name = failure["name"]
            if name in previous:
                next_files[name] = previous[name]
        _write_manifest(root, next_files)
        return {"root": str(root), "recorded": sorted(next_files), "removed": list(plan.removed),
                "failures": failures, "processed": [{"name": name, "sha256": digest, "excerpts": excerpts_by_name[name]}
                             for name, digest in (*plan.additions, *plan.changed) if name in successful],
                "applied": True}


def worker(root: Path) -> int:
    """Serve one preview or confirmation for the local chat command."""
    try:
        wire = sys.stdin.buffer.read(256)
        if len(wire) >= 256:
            raise ValueError('Request too large')
        request = json.loads(wire)
        if not isinstance(request, str):
            raise ValueError('Expected an operation')
        if request != 'preview' and not (request.startswith('confirm ')
                and len(request) == 72 and all(c in '0123456789abcdef' for c in request[8:])):
            raise ValueError('Expected preview or confirmation')
        plan = preview(root)
        data = plan.as_dict()
        del data['root']
        token = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
        if request == 'preview':
            output = {**data, 'token': token}
        elif request == 'confirm ' + token:
            output = apply(plan, root)
            del output['root']
            # The chat result reports every outcome by count, with bounded citations.
            output['processed_count'] = len(output['processed'])
            output['processed'] = output['processed'][:8]
            del output['recorded']
        else:
            raise ValueError('Missing or stale confirmation')
        sys.stdout.buffer.write((json.dumps(output, ensure_ascii=False) + '\n').encode('utf-8'))
        return 0
    except Exception:
        print('Local directory operation failed', file=sys.stderr)
        return 1


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="Owner-configured absolute local directory")
    parser.add_argument("--apply", action="store_true", help="Apply the displayed preview after explicit confirmation")
    parser.add_argument('--worker', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.worker:
        return worker(args.root)
    try:
        plan = preview(args.root)
        output = plan.as_dict()
        if args.apply:
            sys.stdout.write(json.dumps(output, ensure_ascii=False, indent=2) + "\nConfirm apply? Type yes: ")
            sys.stdout.flush()
            if sys.stdin.readline().strip() != "yes":
                return 0
            output = apply(plan, args.root)
        sys.stdout.write(json.dumps(output, ensure_ascii=False, indent=2) + "\n")
        return 0
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"Directory initialization failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
