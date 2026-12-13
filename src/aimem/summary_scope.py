"""Keep the model boundary independent of the local indexing cursor."""
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from . import retained
from .db import connect, init_db
from .extract.registry import discover_files, file_fingerprint, parse_session
from .extraction_policy import allows
from .util import content_hash


def observe(conn, source, message):
    # Mark even locally processed messages. A later grant must not replay them.
    return conn.execute(
        "INSERT OR IGNORE INTO summary_seen(source, fingerprint) VALUES (?,?)",
        (source, content_hash(message.text))).rowcount == 1


def recent(message, boundary):
    if not message.ts:
        return True  # timestamp-free adapters use the content snapshot
    try:
        value = str(message.ts)
        if value.isdigit() and len(value) in (10, 13):
            stamp = datetime.fromtimestamp(int(value) / (1000 if len(value) == 13 else 1), timezone.utc)
        else:
            stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp.astimezone(timezone.utc) >= datetime.fromisoformat(boundary).replace(microsecond=0)
    except (ValueError, TypeError, OverflowError, OSError):
        return False


def batches(texts, limit):
    # Keep each message intact for privacy masking before the model's length cap.
    group, size = [], 0
    for text in texts:
        if group and size + len(text) > limit:
            yield "\n".join(group)
            group, size = [], 0
        group.append(text)
        size += len(text) + 1
    if group:
        yield "\n".join(group)


def capture(cfg, history):
    """Caller owns sync_lock. Do not install an incomplete baseline."""
    tasks = []
    boundary = datetime.now(timezone.utc).isoformat()
    with closing(connect(cfg.db_path)) as conn:
        init_db(conn)
        with conn:
            for source, root in cfg.sources.items():
                if source != "dsh" and not Path(root).is_dir():
                    raise ValueError("source_unavailable")
                for fp in discover_files(source, root):
                    key = file_fingerprint(source, fp)[0]
                    parsed = parse_session(source, fp)
                    if parsed is None:
                        raise ValueError("source_unreadable")
                    for session in parsed if isinstance(parsed, list) else [parsed]:
                        if not session:
                            continue
                        texts = []
                        for msg in session.human_messages:
                            observe(conn, source, msg)
                            if history and allows(cfg, source) and not retained.blocked(
                                    conn, source, content_hash(msg.text)):
                                texts.append(msg.text)
                        for body in batches(texts, int(cfg.llm.get("max_batch_chars") or 6000)):
                            tasks.append((source, key, body, session.project,
                                          session.scope or "global"))
    return boundary, tasks
