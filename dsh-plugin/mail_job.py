"""One finite, explicitly confirmed Outlook import. No recurring mailbox polling."""
import hashlib
import json
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone

from aimem.email.scope import valid_folder_identity

ACTIVE = ("queued", "running")
TRANSITIONS = {"pause": (ACTIVE, "paused"), "resume": (("paused", "blocked"), "queued"),
               "cancel": (ACTIVE + ("paused", "blocked"), "cancelled")}


def fingerprint(cfg):
    email = cfg.email
    keys = ("plugin_outlook_enabled", "plugin_outlook_folders", "plugin_outlook_folder",
            "plugin_outlook_identities", "memory_scope")
    values = [str(cfg.db_path), cfg.llm.get("summary_since"), *(email.get(k) for k in keys)]
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def bound(email, scope):
    bindings = email.get("plugin_outlook_identities")
    return (isinstance(bindings, dict) and
            all(valid_folder_identity(bindings.get(f)) for f in scope["folders"]))


def _edit(home, change=None, *, create=False):
    path = home / "outlook-initialization.sqlite"
    if not create and not path.exists():
        return None
    database = path if change else path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(database, uri=not change)) as conn, conn:
        if change:
            conn.execute("BEGIN IMMEDIATE")
        if create:
            conn.execute("CREATE TABLE IF NOT EXISTS job(id INTEGER PRIMARY KEY, data TEXT NOT NULL)")
        elif not conn.execute("SELECT 1 FROM sqlite_master WHERE name='job'").fetchone():
            return None
        row = conn.execute("SELECT data FROM job WHERE id=1").fetchone()
        job = json.loads(row[0]) if row else None
        if change:
            job = change(job)
            if job is not None:
                conn.execute("INSERT OR REPLACE INTO job VALUES(1,?)", (json.dumps(job),))
        return job


def public(job):
    return {k: v for k, v in job.items() if k not in ("scope", "stalls")} if job else None


def status(home):
    return public(_edit(home))


def enqueue(cfg):
    cutoff = datetime.now(timezone.utc).replace(second=0, microsecond=0).isoformat()
    job = dict(id=uuid.uuid4().hex, state="queued", cutoff=cutoff, scope=fingerprint(cfg),
               rounds=0, new=0, pending=len(cfg.email["memory_scope"]["folders"]), stalls=0)
    return public(_edit(cfg.home, lambda _: job, create=True))


def invalidate(home):
    def change(job):
        if job and job["state"] in ACTIVE + ("paused", "blocked"):
            job.update(state="invalidated")
        return job
    _edit(home, change)


def control(home, request):
    def change(job):
        states, target = TRANSITIONS[request["command"]]
        if not job or job["id"] != request["id"] or job["state"] not in states:
            raise ValueError("stale job")
        job.update(state=target, stalls=0)
        return job
    return public(_edit(home, change))


def run_locked(cfg, sync, stop):
    """Caller holds the cross-process database lock, including during claim and finalization."""
    job = _edit(cfg.home)
    if not job or job["state"] not in ACTIVE:
        return

    def update(**values):
        def change(current):
            if current and current["id"] == job["id"]:
                if current["state"] not in ACTIVE:
                    values.pop("state", None)
                current.update(values)
            return current
        return _edit(cfg.home, change)

    if (job["scope"] != fingerprint(cfg) or not cfg.email.get("plugin_outlook_enabled")
            or not bound(cfg.email, cfg.email["memory_scope"])):
        update(state="invalidated")
        return

    def stopped():
        current = status(cfg.home)
        return stop.is_set() or not current or current["id"] != job["id"] or current["state"] not in ACTIVE

    update(state="running")
    if stopped():
        return
    cfg.sources = {}
    cfg.llm = {**cfg.llm, "enabled": False}
    cfg.email.update(sync_enabled=True, _stop=stopped, _cutoff=datetime.fromisoformat(job["cutoff"]))
    try:
        report = sync(cfg, trigger="initialization")
        mail = report.get("outlook", {})
    except Exception:
        mail = {}
    remaining = sum(mail.get("remaining_days", {}).values())
    progress = (mail.get("windows_done", 0) > 0 and remaining < job.get("remaining", float("inf")))
    stalls = 0 if progress and not mail.get("errors") else job["stalls"] + 1
    if mail.get("folders_failed") or mail.get("error_type") == "InvalidMailScope":
        state = "invalidated"
    elif mail.get("status") == "ok" and not mail.get("folders_pending"):
        state = "completed"
    elif stalls >= (10 if mail.get("dense_windows") and not mail.get("errors") else 3):
        state = "blocked"
    else:
        state = "queued"
    update(state=state, rounds=job["rounds"] + 1, new=job["new"] + mail.get("new", 0),
           stalls=stalls, remaining=remaining if "remaining_days" in mail else job.get("remaining", 0),
           pending=mail.get("folders_pending", job["pending"]))
