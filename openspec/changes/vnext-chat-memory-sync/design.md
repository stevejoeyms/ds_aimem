# Design: vNext Chat Memory, Hybrid Recall & Passive Sync

## 1. Core Invariants
1. **Fail-Closed Journal**: `MemoryStore._log_event()` propagates exceptions if the configured external `journal` callable fails; `retract`/`reject`/`supersede` never silently lose audit state.
2. **Instant Write Path (`remember`)**: Writes directly to SQLite `memory` + refreshes `memory_fts` (`status='active'`, deterministic ID / tombstone check). If `kind == 'preference'` or key maps to `language`/`verbosity`/`answer_order`, rebuilds `prompt-preferences.json` immediately. Does **not** invoke BGE embedding on the write path.
3. **High-Confidence `llm_extract` Promotion**: `digest()` promotes `source_type NOT LIKE 'llm:%'` unconditionally, and promotes `source_type LIKE 'llm:%'` only when `confidence >= 0.9` (preserving existing verbatim quote anchoring at ingest time).
4. **Outlook Folder Boundary**: Live scanning/ingestion still requires owner-configured folders; once ingested into SQLite, `recall` / `email_evidence_recall` may surface digested Outlook evidence.

## 2. Hybrid `recall` Pipeline (`dsh-plugin/plugin_runtime.py` + `src/aimem/retrieval.py` / `mcp_server.py`)
```
query ─▶ literal + FTS5 evidence ─┬─(hits < limit & BGE available)─▶ BGE semantic ─┐
                                  └─(hits >= limit or BGE down)───────────────────┼─▶ RRF + source_id dedup ─▶ top K
query ─▶ memory_search (FTS5) + 1-2 hop KG neighbor expansion ────────────────────┘
```
- **Semantic Fallback**: `plugin_runtime.py` passes a lazy `semantic` callback backed by `embedding_runtime.py` + `embed.py` (`bge-small-zh-v1.5-q8_0.gguf`). Any `llama-server` startup/HTTP error degrades silently to FTS5/literal results.
- **KG Neighborhood Fusion**: Extract query entities/terms matching `kg_nodes` aliases, traverse 1–2 hops via `graph.query()`, map linked `evidence_id` / `memory_id` hits, and fuse into `recall` ranking via `rrf_fuse()`.
- **Source/Thread Deduplication**: Collapse multiple hits sharing the same `source_id` (or normalized email thread/conversation key) so at most 1–2 hits per source occupy Top-K.
- **Tool Annotations**: Annotate read-only MCP tools (`recall`, `memory_graph`, `status`, etc.) with `ToolAnnotations(readOnlyHint=True)` when supported by FastMCP; `remember` and `sync_now` remain write/mutating tools.

## 3. Passive Background Sync
- `sync_now` remains the single entrypoint for `extract_kg`, `llm_extract`, `digest`, incremental BGE embedding (`refresh_local_index`), and backup.
- `plugin_runtime.py` supports an optional throttled/debounced background `sync_now` trigger (e.g., `AIMEM_PASSIVE_SYNC_INTERVAL_HOURS`, default 24h, non-blocking daemon thread with lock) alongside DSH Regular tasks.
