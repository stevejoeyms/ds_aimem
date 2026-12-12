"""SQLite 连接与 schema。WAL 模式；FTS5 用 unicode61 + 预分词。

v6：留存去重会话、邻接引用及清理标记，升级前备份旧库。
v2（0.1.1）新增：memory.batch_id / extractor_version（批次纠错）、
entity_alias（实体归一）、conflict（矛盾挂起）、llm_extract_state（防重）、
memory_embedding / query_cache（语义召回）。旧库 init_db 时自动迁移。
v5（0.1.27）新增：memory.quality / quality_at / decay_at（自动裁决与 TTL）、
review_decision（无人工评审的裁决审计）。全部为 ADD COLUMN / CREATE TABLE，
不重建 memory 表，不破坏既有 CHECK 与索引。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_VERSION = "6"

# 自动裁决新增列（幂等 ADD COLUMN；旧库在 init_db 时补齐）
_MEMORY_EXTRA_COLUMNS = (
    ("quality", "REAL"),
    ("quality_at", "TEXT"),
    ("decay_at", "TEXT"),
)

DDL = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS memory (
  memory_id   TEXT PRIMARY KEY,
  subject     TEXT NOT NULL DEFAULT 'user',
  predicate   TEXT NOT NULL,
  value       TEXT NOT NULL,
  scope       TEXT NOT NULL DEFAULT 'global',
  project     TEXT,
  status      TEXT NOT NULL DEFAULT 'candidate'
              CHECK (status IN ('candidate','active','superseded','retracted','rejected')),
  confidence  REAL NOT NULL DEFAULT 0.5,
  source_type TEXT NOT NULL,
  source_id   TEXT,
  valid_from  TEXT,
  valid_to    TEXT,
  superseded_by TEXT,
  recorded_at TEXT NOT NULL,
  updated_at  TEXT,
  note        TEXT,
  batch_id    TEXT,
  extractor_version TEXT,
  quality REAL, quality_at TEXT, decay_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_memory_status ON memory(status);
CREATE INDEX IF NOT EXISTS idx_memory_scope  ON memory(scope);
CREATE UNIQUE INDEX IF NOT EXISTS idx_memory_fact ON memory(subject, predicate, value, scope);
CREATE INDEX IF NOT EXISTS idx_memory_batch ON memory(batch_id);

CREATE TABLE IF NOT EXISTS review_decision (
  memory_id  TEXT PRIMARY KEY,
  action     TEXT NOT NULL CHECK (action IN ('promote','weak','reject','expire')),
  quality    REAL,
  reason     TEXT,
  policy_ver TEXT NOT NULL,
  decided_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_review_decision_action ON review_decision(action, decided_at);

CREATE TABLE IF NOT EXISTS evidence (
  evidence_id  TEXT PRIMARY KEY,
  kind         TEXT NOT NULL,
  source_type  TEXT NOT NULL,
  source_id    TEXT NOT NULL,
  locator      TEXT,
  speaker      TEXT,
  ts           TEXT,
  excerpt      TEXT,
  content_hash TEXT,
  created_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_evidence_source ON evidence(source_type, source_id);

CREATE TABLE IF NOT EXISTS memory_evidence (
  memory_id   TEXT NOT NULL REFERENCES memory(memory_id) ON DELETE CASCADE,
  evidence_id TEXT NOT NULL REFERENCES evidence(evidence_id),
  PRIMARY KEY (memory_id, evidence_id)
);

CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(text, memory_id UNINDEXED, tokenize='unicode61');
CREATE VIRTUAL TABLE IF NOT EXISTS evidence_fts USING fts5(text, evidence_id UNINDEXED, tokenize='unicode61');

CREATE TABLE IF NOT EXISTS graph_node (
  node_id    TEXT PRIMARY KEY,
  kind       TEXT NOT NULL,
  name       TEXT NOT NULL,
  attrs      TEXT NOT NULL DEFAULT '{}',
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS graph_edge (
  edge_id     TEXT PRIMARY KEY,
  src         TEXT NOT NULL,
  dst         TEXT NOT NULL,
  rel         TEXT NOT NULL,
  valid_from  TEXT,
  valid_to    TEXT,
  status      TEXT NOT NULL DEFAULT 'active',
  memory_id   TEXT,
  evidence_id TEXT,
  updated_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_edge_rel ON graph_edge(rel);
CREATE INDEX IF NOT EXISTS idx_edge_src ON graph_edge(src);
CREATE INDEX IF NOT EXISTS idx_edge_dst ON graph_edge(dst);

CREATE TABLE IF NOT EXISTS files (
  path       TEXT PRIMARY KEY,
  source     TEXT NOT NULL,
  size       INTEGER,
  mtime      REAL,
  parsed_at  TEXT,
  line_count INTEGER,
  status     TEXT,
  error      TEXT
);
CREATE TABLE IF NOT EXISTS sync_log (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  started_at  TEXT,
  finished_at  TEXT,
  summary     TEXT
);
CREATE TABLE IF NOT EXISTS tool_use_stat (
  path    TEXT NOT NULL,
  project TEXT NOT NULL,
  tool    TEXT NOT NULL,
  source  TEXT NOT NULL,
  uses    INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (path, tool)
);

CREATE TABLE IF NOT EXISTS entity_alias (
  alias      TEXT PRIMARY KEY,
  canonical  TEXT NOT NULL,
  rule       TEXT NOT NULL DEFAULT 'norm',
  created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_alias_canonical ON entity_alias(canonical);

CREATE TABLE IF NOT EXISTS graph_entity_alias (
  kind TEXT NOT NULL,
  alias_key TEXT NOT NULL,
  canonical TEXT NOT NULL,
  PRIMARY KEY (kind, alias_key)
);

CREATE TABLE IF NOT EXISTS conflict (
  memory_id_a TEXT NOT NULL,
  memory_id_b TEXT NOT NULL,
  predicate   TEXT,
  scope       TEXT,
  detected_at TEXT,
  resolved    INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (memory_id_a, memory_id_b)
);

CREATE TABLE IF NOT EXISTS llm_extract_state (
  content_hash TEXT PRIMARY KEY,
  source_id    TEXT,
  model        TEXT,
  drafts       INTEGER,
  done_at      TEXT
);

CREATE TABLE IF NOT EXISTS memory_embedding (
  memory_id  TEXT PRIMARY KEY,
  model      TEXT,
  dim        INTEGER,
  vec        BLOB,
  updated_at TEXT
);

-- LLM 实体/关系抽取的记账表：payload 是校验过的原始结果，图谱重建时读取。
CREATE TABLE IF NOT EXISTS kg_extract_state (
  content_hash TEXT PRIMARY KEY,
  source_id    TEXT,
  model        TEXT,
  payload      TEXT NOT NULL,
  done_at      TEXT
);

-- 会话日志消息级游标：只处理新增消息；文件被改写则 prefix_hash 失配，整份重解析。
CREATE TABLE IF NOT EXISTS msg_cursor (
  path        TEXT PRIMARY KEY,
  msgs        INTEGER NOT NULL DEFAULT 0,
  prefix_hash TEXT,
  updated_at  TEXT
);

CREATE TABLE IF NOT EXISTS query_cache (
  query      TEXT PRIMARY KEY,
  expansion  TEXT,
  created_at TEXT
);
"""


def connect(db_path) -> sqlite3.Connection:
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone():
        row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        if row and int(row[0]) > int(SCHEMA_VERSION):
            raise ValueError("Unsupported newer aimem schema")
        if row and int(row[0]) < int(SCHEMA_VERSION):
            filename = conn.execute("PRAGMA database_list").fetchone()[2]
            if filename:
                _backup_before_upgrade(conn, Path(filename), int(row[0]))
    # SQLite executescript commits pending transactions, so build one atomic script.
    from . import retained
    cols = {r[1] for r in conn.execute("PRAGMA table_info(memory)")}
    extra = (("batch_id", "TEXT"), ("extractor_version", "TEXT")) + _MEMORY_EXTRA_COLUMNS
    alters = "".join(f"ALTER TABLE memory ADD COLUMN {name} {typ};"
                     for name, typ in extra if cols and name not in cols)
    with conn:
        conn.executescript("BEGIN IMMEDIATE;" + alters + DDL + retained.DDL)
        conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('schema_version',?)",
                     (SCHEMA_VERSION,))


def _backup_before_upgrade(conn, path, version):
    import os
    import tempfile
    from contextlib import closing
    target = path.with_name(path.name + (".pre-v5" if version < 5 else ".pre-v6"))
    if target.is_file() and target.stat().st_size > 0:
        return
    if conn.in_transaction:
        raise RuntimeError("Commit before upgrading aimem")
    fd, name = tempfile.mkstemp(dir=path.parent)
    os.close(fd)
    try:
        with closing(sqlite3.connect(name)) as dest:
            conn.backup(dest)
        os.replace(name, target)
    finally:
        Path(name).unlink(missing_ok=True)


def fts_delete(conn: sqlite3.Connection, memory_id: str) -> None:
    rowids = [r[0] for r in conn.execute(
        "SELECT rowid FROM memory_fts WHERE memory_id=?", (memory_id,))]
    for rid in rowids:
        conn.execute("DELETE FROM memory_fts WHERE rowid=?", (rid,))


def fts_insert(conn: sqlite3.Connection, memory_id: str, token_text: str) -> None:
    conn.execute("INSERT INTO memory_fts(text, memory_id) VALUES(?, ?)",
                 (token_text, memory_id))
