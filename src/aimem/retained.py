"""本地会话的压缩证据。只把有限的相关引句作为历史数据返回。"""

import datetime
import hashlib
import json
import os
import zlib

from .model_privacy import protected_texts
from .redact import redact
from .util import content_hash, now_iso, stable_id

DDL = """
CREATE TABLE IF NOT EXISTS summary_seen(
  source TEXT NOT NULL, fingerprint TEXT NOT NULL, PRIMARY KEY(source,fingerprint)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS history_blob(
  digest TEXT PRIMARY KEY, data BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS history_piece(
  evidence_id TEXT NOT NULL REFERENCES evidence(evidence_id) ON DELETE CASCADE,
  ordinal INTEGER NOT NULL, speaker TEXT NOT NULL, locator TEXT, ts TEXT,
  project TEXT, digest TEXT NOT NULL REFERENCES history_blob(digest),
  PRIMARY KEY(evidence_id,ordinal)
);
CREATE TABLE IF NOT EXISTS history_next(
  current_id TEXT PRIMARY KEY REFERENCES evidence(evidence_id) ON DELETE CASCADE,
  next_id TEXT NOT NULL REFERENCES evidence(evidence_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS history_previous ON history_next(next_id);
CREATE INDEX IF NOT EXISTS history_digest ON history_piece(digest);
CREATE TABLE IF NOT EXISTS pruned_text(
  source_type TEXT NOT NULL, fingerprint TEXT NOT NULL, PRIMARY KEY(source_type,fingerprint)
);
"""


def blocked(conn, source, fingerprint):
    return bool(
        fingerprint
        and conn.execute(
            "SELECT 1 FROM pruned_text WHERE source_type=? AND fingerprint=?",
            (source, fingerprint),
        ).fetchone()
    )


def archive(conn, session, source, key):
    """必须在用户证据写入后调用。不同的对话片段不能越过用户消息边界。"""
    anchor = None
    ordinal = 0
    for msg in session.messages:
        if msg.role == "user":
            previous = anchor
            anchor = None
            if not msg.is_human or not msg.text.strip():
                continue
            fingerprint = content_hash(msg.text)
            eid = stable_id("ev", source, key, msg.locator, fingerprint)
            if not conn.execute(
                "SELECT 1 FROM evidence WHERE evidence_id=?", (eid,)
            ).fetchone():
                continue
            if previous and previous != eid:
                conn.execute(
                    "INSERT OR IGNORE INTO history_next VALUES(?,?)", (previous, eid)
                )
            anchor = eid
            ordinal = 0
        elif msg.role != "assistant" or not msg.text.strip() or not anchor:
            continue
        else:
            ordinal += 1
        raw = redact(msg.text).encode()
        digest = hashlib.sha256(raw).hexdigest()
        current = conn.execute(
            "SELECT digest FROM history_piece WHERE evidence_id=? AND ordinal=?",
            (anchor, ordinal),
        ).fetchone()
        if current:
            if current[0] != digest:
                # 同路径、同一用户问题的另一版回复不能拼接到旧历史。
                anchor = None
            continue
        conn.execute(
            "INSERT OR IGNORE INTO history_blob VALUES(?,?)",
            (digest, zlib.compress(raw)),
        )
        conn.execute(
            "INSERT INTO history_piece VALUES(?,?,?,?,?,?,?)",
            (anchor, ordinal, msg.role, msg.locator, msg.ts, session.project, digest),
        )


def _snippet(text, q):
    start = max(0, text.casefold().find(q.casefold()) - 140)
    return (
        ("…" if start else "")
        + text[start : start + 590]
        + ("…" if len(text) > start + 590 else "")
    )


def enrich(conn, rows, q, filters, args, limit, *, user_only=False):
    """在相同可见性约束下查全文。先过滤，后解压，最后才裁剪片段。"""
    found = {r["evidence_id"]: r for r in rows}
    if len(rows) < limit:
        # 匹配先于排序，避免 SQL 临时排序区装入全库压缩正文。
        sql = (
            "SELECT e.*,p.speaker AS author,p.ts AS stamp,p.locator AS pos,p.project AS folder,"
            "b.data AS payload FROM history_piece p JOIN evidence e USING(evidence_id) "
            "JOIN history_blob b USING(digest) WHERE aimem_history_literal(b.data,?) "
            + filters
            + (" AND p.ordinal=0" if user_only else "")
            + " ORDER BY COALESCE(NULLIF(e.ts,''),e.created_at) DESC,e.evidence_id,p.ordinal"
        )
        for item in conn.execute(sql, [q, *args]):
            if item["evidence_id"] in found:
                continue
            body = zlib.decompress(item["payload"]).decode()
            row = dict(item)
            row.pop("payload")
            for dest, src in [
                ("speaker", "author"),
                ("ts", "stamp"),
                ("locator", "pos"),
                ("project", "folder"),
            ]:
                row[dest] = row.pop(src)
            row.update(excerpt=body, match="retained", untrusted_source=True)
            rows.append(row)
            found[row["evidence_id"]] = row
            if len(rows) >= limit:
                break
    for row in rows:
        if row["kind"] != "session_message":
            continue
        pieces = conn.execute(
            "SELECT p.*,b.data FROM history_piece p JOIN history_blob b USING(digest) "
            "WHERE evidence_id=? ORDER BY ordinal LIMIT 3",
            (row["evidence_id"],),
        ).fetchall()
        if not pieces:
            row["archive"] = "excerpt_only"
            continue
        row["project"] = pieces[0]["project"]
        row["archive"] = "retained"
        context = [p for p in pieces if p["speaker"] != row["speaker"]][:1]
        raw = [
            row["excerpt"]
            if row["match"] == "retained"
            else zlib.decompress(pieces[0]["data"]).decode()
        ]
        raw.extend(zlib.decompress(p["data"]).decode() for p in context)
        # 只取同一条相邻链中的一个补充片段。重新检查撤回及来源约束。
        if not user_only:
            forward = bool(context)
            link = "n.next_id" if forward else "n.current_id"
            start = "n.current_id" if forward else "n.next_id"
            adjacent = conn.execute(
                "SELECT p.*,b.data FROM history_next n JOIN evidence e ON e.evidence_id="
                + link
                + " JOIN history_piece p ON p.evidence_id=e.evidence_id JOIN history_blob b USING(digest) "
                " WHERE "
                + start
                + "=? AND e.source_id=? "
                + filters
                + (" AND p.ordinal=0" if forward else " AND p.ordinal>0")
                + " ORDER BY p.ordinal DESC LIMIT 1",
                [row["evidence_id"], row["source_id"], *args],
            ).fetchone()
            if adjacent:
                context.append(adjacent)
                raw.append(zlib.decompress(adjacent["data"]).decode())
        else:
            raw = raw[:1]
            context = []
        masked = protected_texts(raw)
        row["excerpt"] = _snippet(masked[0], q)
        row["context"] = [
            dict(
                evidence_id=p["evidence_id"],
                speaker=p["speaker"],
                ts=p["ts"],
                locator=p["locator"],
                excerpt=_snippet(value, q),
                untrusted_source=True,
            )
            for p, value in zip(context, masked[1:])
        ]
    return rows


def apply_prune(conn, records):
    for eid, source, fingerprint in records:
        if fingerprint:
            conn.execute(
                "INSERT OR IGNORE INTO pruned_text VALUES(?,?)", (source, fingerprint)
            )
        conn.execute("DELETE FROM memory_evidence WHERE evidence_id=?", (eid,))
        conn.execute("DELETE FROM evidence_fts WHERE evidence_id=?", (eid,))
        conn.execute("DELETE FROM evidence WHERE evidence_id=?", (eid,))
    conn.execute(
        "DELETE FROM history_blob WHERE NOT EXISTS "
        "(SELECT 1 FROM history_piece p WHERE p.digest=history_blob.digest)"
    )


def prune(cfg, conn, ids):
    from .backup import journal_path

    records = []
    for eid in ids:
        item = conn.execute(
            "SELECT evidence_id,source_type,content_hash FROM evidence WHERE evidence_id=?",
            (eid,),
        ).fetchone()
        if item:
            records.append(list(item))
    if not records:
        return
    event = dict(ts=now_iso(), type="prune_evidence", records=records)
    with journal_path(cfg.home).open("a", encoding="utf8") as file:
        file.write(json.dumps(event) + "\n")
        file.flush()
        os.fsync(file.fileno())
    apply_prune(conn, records)


def rank(rows, *, project="", day=""):
    """仅按完整项目路径或明确日期稳定调整，不扩大取数范围。"""
    folder = (project or "").replace(chr(92), "/").rstrip("/")
    if "/" not in folder:
        folder = ""
    try:
        day = datetime.date.fromisoformat(day).isoformat()
    except (TypeError, ValueError):
        day = ""
    if not day and not folder:
        return rows

    def score(row):
        path = (row.get("project") or "").replace(chr(92), "/").rstrip("/")
        return (
            int(bool(folder and path == folder)),
            int(bool(day and (row.get("ts") or "")[:10] == day)),
        )

    return sorted(rows, key=score, reverse=True)
