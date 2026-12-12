"""记忆台账：唯一权威事实源。

设计要点：
- 确定性 ID（subject+predicate+value+scope 哈希）→ 重复同步天然幂等；
- 撤回/拒绝后同 ID 不复活（T08）；
- 双时间轴：valid_from/valid_to（事实有效性）与 recorded_at（记录时间）；
- FTS5 检索 + LIKE 兜底；scope 隔离（T02）。
"""
from __future__ import annotations

import re
import sqlite3

from .db import fts_delete, fts_insert
from .redact import redact
from .util import clip, now_iso, stable_id

_VALID_STATUS = ("candidate", "active", "superseded", "retracted", "rejected")


class MemoryStore:
    def __init__(self, conn: sqlite3.Connection, journal=None):
        self.conn = conn
        self._journal = journal          # backup.journaler(cfg)：撤回等关键事件写库外日志
        from . import tokenizer as _tk

        self._tokenize = _tk.tokenize

    def _log_event(self, event_type: str, memory_id: str, note=None, **extra) -> None:
        if self._journal:
            self._journal(event_type, memory_id, note, **extra)

    # ---------------- evidence ----------------
    def add_evidence(self, *, kind, source_type, source_id, locator="", speaker="",
                     ts="", excerpt="", content_hash="") -> str:
        eid = stable_id("ev", source_type, source_id, locator, content_hash or clip(excerpt, 64))
        # 凭据脱敏：证据落库即不可还原。指纹仍用原文 content_hash，保持幂等。
        excerpt = clip(redact(excerpt), 600)
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO evidence(evidence_id, kind, source_type, source_id, locator,"
            " speaker, ts, excerpt, content_hash, created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (eid, kind, source_type, source_id, locator, speaker, ts, excerpt,
             content_hash, now_iso()),
        )
        if cur.rowcount and excerpt:   # 证据全文索引（原始归档层可检索）
            tokens = self._tokenize(excerpt)
            if tokens:
                self.conn.execute(
                    "INSERT INTO evidence_fts(text, evidence_id) VALUES(?, ?)",
                    (tokens, eid))
        return eid

    def link_evidence(self, memory_id: str, evidence_id: str) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO memory_evidence(memory_id, evidence_id) VALUES(?, ?)",
            (memory_id, evidence_id),
        )

    # ---------------- memory ----------------
    def add_memory(self, *, predicate, value, subject="user", scope="global", project=None,
                   status="candidate", confidence=0.5, source_type, source_id=None,
                   evidence_id=None, note=None, batch_id=None, extractor_version=None, commit=True):
        """返回 (memory_id, inserted, status)。同事实重复写入幂等；撤回后不复活。"""
        # 凭据脱敏在确定性 ID 之前：同一凭据始终落到同一个 <REDACTED:xxxx> 标签。
        value = clip(redact(value), 300)
        note = redact(note)
        mid = stable_id("mem", subject, predicate, value, scope)
        now = now_iso()
        row = self.conn.execute("SELECT * FROM memory WHERE memory_id=?", (mid,)).fetchone()
        if row is None:
            self.conn.execute(
                "INSERT INTO memory(memory_id, subject, predicate, value, scope, project, status,"
                " confidence, source_type, source_id, valid_from, valid_to, superseded_by,"
                " recorded_at, updated_at, note, batch_id, extractor_version)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (mid, subject, predicate, value, scope, project, status, float(confidence),
                 source_type, source_id, now if status == "active" else None, None, None,
                 now, now, note, batch_id, extractor_version),
            )
            inserted, cur = True, status
        else:
            inserted = False
            cur = row["status"]
            if cur in ("retracted", "rejected"):
                return mid, False, cur
            if float(confidence) > (row["confidence"] or 0.0):
                self.conn.execute(
                    "UPDATE memory SET confidence=?, updated_at=? WHERE memory_id=?",
                    (float(confidence), now, mid),
                )
        if evidence_id:
            self.link_evidence(mid, evidence_id)
        self._fts_refresh(mid)
        if commit:
            self.conn.commit()
        return mid, inserted, cur

    def _fts_refresh(self, memory_id: str) -> None:
        row = self.conn.execute(
            "SELECT subject, predicate, value FROM memory WHERE memory_id=?", (memory_id,)
        ).fetchone()
        fts_delete(self.conn, memory_id)
        if row:
            fts_insert(self.conn, memory_id,
                       self._tokenize(" ".join([row["subject"], row["predicate"], row["value"]])))

    def get(self, memory_id: str):
        row = self.conn.execute("SELECT * FROM memory WHERE memory_id=?", (memory_id,)).fetchone()
        if row is None:
            return None
        d = dict(row)
        d["evidence"] = [dict(r) for r in self.conn.execute(
            "SELECT e.* FROM memory_evidence me JOIN evidence e ON e.evidence_id = me.evidence_id"
            " WHERE me.memory_id=?", (memory_id,))]
        return d

    # ---------------- 状态机 ----------------
    def pending(self, limit: int = 50):
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM memory WHERE status='candidate'"
            " ORDER BY confidence DESC, recorded_at DESC LIMIT ?", (limit,))]

    def promote(self, memory_id: str, note=None) -> bool:
        now = now_iso()
        cur = self.conn.execute("SELECT status FROM memory WHERE memory_id=?", (memory_id,)).fetchone()
        if cur is None:
            raise KeyError(memory_id)
        if cur["status"] != "candidate":
            return False
        self.conn.execute(
            "UPDATE memory SET status='active', valid_from=COALESCE(valid_from, ?),"
            " updated_at=?, note=COALESCE(?, note) WHERE memory_id=?",
            (now, now, note, memory_id))
        self.conn.commit()
        return True

    def reject(self, memory_id: str, note=None) -> bool:
        now = now_iso()
        cur = self.conn.execute("SELECT status FROM memory WHERE memory_id=?", (memory_id,)).fetchone()
        if cur is None:
            raise KeyError(memory_id)
        if cur["status"] != "candidate":
            return False
        self.conn.execute(
            "UPDATE memory SET status='rejected', updated_at=?, note=COALESCE(?, note)"
            " WHERE memory_id=?", (now, note, memory_id))
        self.conn.commit()
        self._log_event("reject", memory_id, note)
        return True

    def retract(self, memory_id: str, reason=None, note=None) -> bool:
        """撤回：active/candidate -> retracted，valid_to 封口。note 是 reason 别名。"""
        reason = reason or note
        now = now_iso()
        cur = self.conn.execute("SELECT status FROM memory WHERE memory_id=?", (memory_id,)).fetchone()
        if cur is None:
            raise KeyError(memory_id)
        if cur["status"] not in ("active", "candidate"):
            return False
        self.conn.execute(
            "UPDATE memory SET status='retracted', valid_to=COALESCE(valid_to, ?),"
            " updated_at=?, note=COALESCE(?, note) WHERE memory_id=?",
            (now, now, reason, memory_id))
        self.conn.commit()
        self._log_event("retract", memory_id, reason)
        return True

    def supersede(self, old_id: str, new_id: str, note=None) -> bool:
        now = now_iso()
        cur = self.conn.execute("SELECT status FROM memory WHERE memory_id=?", (old_id,)).fetchone()
        if cur is None:
            raise KeyError(old_id)
        if cur["status"] not in ("active", "candidate"):
            return False
        self.conn.execute(
            "UPDATE memory SET status='superseded', valid_to=COALESCE(valid_to, ?),"
            " superseded_by=?, updated_at=?, note=COALESCE(?, note) WHERE memory_id=?",
            (now, new_id, now, note, old_id))
        self.conn.commit()
        self._log_event("supersede", old_id, note, superseded_by=new_id)
        return True

    def counts(self) -> dict:
        return {r["status"]: r["n"] for r in self.conn.execute(
            "SELECT status, COUNT(*) AS n FROM memory GROUP BY status")}

    # ---------------- 检索 ----------------
    def search(self, query, *, status="active", scope=None, as_of=None, limit=10,
               visible_only=False) -> list[dict]:
        """status: 'active' | 'candidate' | ... | 'any'；给 as_of 时按历史有效性查询。"""
        q = (query or "").strip()
        if not q:
            return []
        conds, params = [], []
        if as_of:
            conds.append("COALESCE(m.valid_from, m.recorded_at) <= ?")
            params.append(as_of)
            conds.append("(m.valid_to IS NULL OR m.valid_to > ?)")
            params.append(as_of)
            conds.append("m.status != 'rejected'")
        else:
            statuses = (status,) if isinstance(status, str) else tuple(status)
            if statuses and statuses != ("any",):
                conds.append("m.status IN (%s)" % ",".join("?" * len(statuses)))
                params.extend(statuses)
            conds.append("(m.valid_to IS NULL OR m.valid_to > ?)")
            params.append(now_iso())
        if scope:
            conds.append("(m.scope = ? OR m.scope = 'global')")
            params.append(scope)

        if visible_only:
            from .chat_recall import _eligible
            conds.append(_eligible())
        rows: list[dict] = []
        toks = self._tokenize(q)
        unique_toks = list(dict.fromkeys(toks.split())) if toks else []
        if unique_toks:
            match = " ".join('"%s"' % t for t in unique_toks)
            sql = ("SELECT m.*, bm25(memory_fts) AS rank FROM memory_fts f"
                   " JOIN memory m ON m.memory_id = f.memory_id"
                   " WHERE memory_fts MATCH ?")
            if conds:
                sql += " AND " + " AND ".join(conds)
            sql += " ORDER BY rank LIMIT ?"
            try:
                rows = [dict(r) for r in self.conn.execute(sql, [match] + params + [limit])]
            except sqlite3.OperationalError:
                rows = []
            if not rows and len(unique_toks) > 1:
                or_match = " OR ".join('"%s"' % t for t in unique_toks)
                try:
                    rows = [dict(r) for r in self.conn.execute(sql, [or_match] + params + [limit])]
                except sqlite3.OperationalError:
                    rows = []
        if not rows:  # LIKE 兜底（分词器换挡/特殊符号时）
            words = list(dict.fromkeys([w for w in (unique_toks or re.split(r"\s+", q)) if w]))[:8]
            if words:
                like_sql = ("SELECT m.* FROM memory m WHERE ("
                            + " OR ".join(["(m.value LIKE ? OR m.subject LIKE ? OR m.predicate LIKE ?)"] * len(words))
                            + ")")
                like_params: list = []
                for word in words:
                    pat = "%" + word + "%"
                    like_params += [pat, pat, pat]
                if conds:
                    like_sql += " AND " + " AND ".join(conds)
                    like_params += params
                like_sql += " ORDER BY m.updated_at DESC LIMIT ?"
                like_params.append(limit)
                rows = [dict(r) for r in self.conn.execute(like_sql, like_params)]
        return rows

    def search_evidence(self, query, *, source_type=None, limit=10) -> list:
        """检索原始证据摘录（L1/L2 归档层）。返回一律带 untrusted_source=True。"""
        import sqlite3 as _sq
        q = (query or "").strip()
        if not q:
            return []
        conds, params = [], []
        if source_type:
            conds.append("e.source_type = ?")
            params.append(source_type)
        rows: list = []
        toks = self._tokenize(q)
        if toks:
            match = " ".join('"%s"' % t for t in toks.split())
            sql = ("SELECT e.*, bm25(evidence_fts) AS rank FROM evidence_fts f"
                   " JOIN evidence e ON e.evidence_id = f.evidence_id"
                   " WHERE evidence_fts MATCH ?")
            if conds:
                sql += " AND " + " AND ".join(conds)
            sql += " ORDER BY rank LIMIT ?"
            try:
                rows = [dict(r) for r in self.conn.execute(sql, [match] + params + [limit])]
            except _sq.OperationalError:
                rows = []
        if not rows:
            sql = "SELECT * FROM evidence e WHERE e.excerpt LIKE ?"
            params2 = ["%" + q + "%"]
            if source_type:
                sql += " AND e.source_type = ?"
                params2.append(source_type)
            sql += " ORDER BY e.created_at DESC LIMIT ?"
            params2.append(limit)
            rows = [dict(r) for r in self.conn.execute(sql, params2)]
        for r in rows:
            r["untrusted_source"] = True
        return rows

    def active_all(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM memory WHERE status='active' ORDER BY scope, predicate")]
