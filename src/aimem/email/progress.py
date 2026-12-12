"""Durable per-folder Outlook window planning, independent of COM and scheduling."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib


@dataclass(frozen=True)
class Window:
    start: datetime
    end: datetime


def _minute(value):
    if value.utcoffset() is None:
        raise ValueError("An offset-aware date is required")
    return value.astimezone(timezone.utc).replace(second=0, microsecond=0)


def _key(folder, store_id, folder_id, floor):
    # A recreated/moved folder or changed history scope cannot inherit the cursor.
    fields = (folder, store_id, folder_id, floor.isoformat())
    if not all(fields):
        raise ValueError("Folder identity is incomplete")
    return hashlib.sha256("\0".join(fields).encode("utf-8")).hexdigest()


def plan(conn, *, folder, store_id, folder_id, history_from, now, batch_minutes=1440):
    """Return key and next half-open UTC interval, without advancing progress.

    Caller must prove completeness of a window. A capped or errored scan is not
    proof. One cooperating writer must hold the database lock during the cycle.
    """
    floor, ceiling = _minute(history_from), _minute(now)
    if history_from != floor:
        raise ValueError("History start must align to a minute")
    if not 1 <= batch_minutes <= 1440:
        raise ValueError("Invalid Outlook window size")
    key = _key(folder, store_id, folder_id, floor)
    conn.execute("CREATE TABLE IF NOT EXISTS outlook_progress (scope_key TEXT PRIMARY KEY, covered_to TEXT NOT NULL)")
    conn.execute("INSERT INTO outlook_progress(scope_key, covered_to) VALUES(?,?) "
                 "ON CONFLICT(scope_key) DO NOTHING", (key, floor.isoformat()))
    row = conn.execute("SELECT covered_to FROM outlook_progress WHERE scope_key=?", (key,)).fetchone()
    start = datetime.fromisoformat(row[0])
    if start < floor or start != _minute(start):
        raise ValueError("Invalid saved Outlook checkpoint")
    return key, Window(start, min(start + timedelta(minutes=batch_minutes), ceiling)) if start < ceiling else None


def saved_progress(conn, *, folder, identity, history_from):
    """Read the committed checkpoint for this exact grant, never initialize it."""
    floor = _minute(history_from)
    key = _key(folder, *identity, floor)
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' "
                                        "AND name IN ('outlook_progress', 'outlook_recheck')")}
    row = (conn.execute("SELECT covered_to FROM outlook_progress WHERE scope_key=?", (key,)).fetchone()
           if 'outlook_progress' in tables else None)
    if row is None:
        return {'status': 'not_started'}
    covered = datetime.fromisoformat(row[0])
    if covered < floor or covered != _minute(covered):
        raise ValueError('Invalid saved Outlook checkpoint')
    result = {'status': 'checkpoint_saved', 'covered_to_utc': covered.astimezone(timezone.utc).isoformat()}
    if 'outlook_recheck' in tables:
        scan = conn.execute("SELECT next_at,stop_at FROM outlook_recheck WHERE scope_key=?", (key,)).fetchone()
        if scan:
            start, stop = map(datetime.fromisoformat, scan)
            if not floor <= start <= stop <= covered or any(v != _minute(v) for v in (start, stop)):
                raise ValueError('Invalid saved Outlook recheck checkpoint')
            result['recheck_pending'] = start < stop
    return result


def advance(conn, key, window, *, complete):
    """Advance only an exhaustively scanned, committed interval; callers own the transaction."""
    if complete is not True:
        return False
    if window.end <= window.start or window.start != _minute(window.start) or window.end != _minute(window.end):
        raise ValueError("Invalid Outlook interval")
    saved = conn.execute("SELECT covered_to FROM outlook_progress WHERE scope_key=?", (key,)).fetchone()
    if not saved or datetime.fromisoformat(saved[0]) != window.start:
        return False
    result = conn.execute("UPDATE outlook_progress SET covered_to=? WHERE scope_key=? AND covered_to=?",
                          (window.end.isoformat(), key, saved[0]))
    return result.rowcount == 1


def plan_recheck(conn, key, *, history_from, now):
    """Freeze a recent sweep over already covered mail, independent of forward progress."""
    now, floor = _minute(now), _minute(history_from)
    conn.execute("CREATE TABLE IF NOT EXISTS outlook_recheck (scope_key TEXT PRIMARY KEY, "
                 "next_at TEXT NOT NULL, stop_at TEXT NOT NULL, not_before TEXT NOT NULL)")
    row = conn.execute("SELECT next_at, stop_at, not_before FROM outlook_recheck WHERE scope_key=?",
                       (key,)).fetchone()
    if row is not None:
        start, stop, not_before = map(datetime.fromisoformat, row)
        if not floor <= start <= stop or any(v != _minute(v) for v in (start, stop, not_before)):
            raise ValueError("Invalid Outlook recheck checkpoint")
        if start < stop:
            return Window(start, min(start + timedelta(days=1), stop)), stop
        if now < not_before:
            return None, None
    covered, = conn.execute("SELECT covered_to FROM outlook_progress WHERE scope_key=?", (key,)).fetchone()
    start, stop = max(floor, now - timedelta(days=3)), min(now, datetime.fromisoformat(covered))
    if start >= stop:
        return None, None
    conn.execute("INSERT INTO outlook_recheck VALUES(?,?,?,?) ON CONFLICT(scope_key) DO UPDATE "
                 "SET next_at=excluded.next_at, stop_at=excluded.stop_at, not_before=excluded.not_before",
                 (key, start.isoformat(), stop.isoformat(), now.isoformat()))
    return Window(start, min(start + timedelta(days=1), stop)), stop


def advance_recheck(conn, key, window, *, stop, now):
    if not window.start < window.end <= stop:
        raise ValueError("Invalid Outlook recheck interval")
    # A completed sweep can restart on the next daily run, not on every tool retry.
    not_before = _minute(now) + timedelta(days=int(window.end == stop))
    result = conn.execute("UPDATE outlook_recheck SET next_at=?, not_before=? "
                          "WHERE scope_key=? AND next_at=? AND stop_at=?",
                          (window.end.isoformat(), not_before.isoformat(), key,
                           window.start.isoformat(), stop.isoformat()))
    return result.rowcount == 1
