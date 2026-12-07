# Proposal: vNext Chat Memory, Hybrid Recall & Passive Sync

## Threat Model & Scope
- **Threat Model**: **T1 single-user local trusted work environment** (single owner on personal machine; no multi-user / shared-session delegation).
- **In Scope**:
  1. **Instant Chat Write (`remember`)**: Expose `remember` MCP tool in DSH chat for immediate SQLite + `memory_fts` persistence (plus immediate `prompt-preferences.json` refresh for preference memories) without synchronous BGE embedding.
  2. **Digested Outlook Email Recall**: Allow DSH chat `recall` (and/or `email_evidence_recall`) to retrieve already-digested Outlook email evidence/memories while preserving the owner-configured folder boundary for ingestion/live reads.
  3. **Hybrid `recall` (BGE Semantic + 1–2 Hop KG + RRF)**: Wire local BGE `semantic` fallback into `recall`, fuse 1–2 hop closed-ontology KG neighbors via RRF, and gracefully degrade to FTS5 if BGE is unavailable.
  4. **Top-K Source/Thread Deduplication**: Prevent a single `source_id` or email thread from occupying multiple Top-K slots in `recall`.
  5. **Read-Only `memory_graph` in DSH Chat**: Expose `memory_graph(evidence_only=True)` with MCP `readOnlyHint` annotations and clear tool instructions separating `recall` vs `memory_graph`.
  6. **High-Confidence `llm_extract` Auto-Promotion (Option B)**: In `digest()`, auto-promote `llm:*` candidates with `confidence >= 0.9` (and verified verbatim `quote`) to `active`, backed by `retract`.
  7. **Passive Background Digestion**: Support passive startup `sync_now(include_outlook=False)` with 24h cooldown (`maybe_start_passive_sync`, configurable via `AIMEM_PASSIVE_SYNC_INTERVAL_HOURS`) plus explicit `sync_now` / DSH Regular for incremental ingestion, `kg_extract`, `llm_extract`, `digest`, incremental BGE embedding, and daily backup—with **no** manual frontend embedding button.
  8. **Fail-Closed External Journal**: Remove silent `except Exception: pass` in `MemoryStore._log_event()` so journal write failures raise explicitly.
  9. **OpenSpec & Layered Gate Cleanup**: Initialize OpenSpec baseline, remove dangling `docs/MEMORY-BACKLOG.md` reference in `dsh-plugin/README.md`, and separate Cross-Platform Core Gate from Windows/DSH/Local-BGE Gate.
- **Out of Scope**:
  - `owner_chat.py` multi-user/shared-session isolation.
  - External graph/vector infrastructure (Neo4j, pgvector, Docker).
  - Open-domain LLM entity merging.
  - Manual frontend UI button for triggering embedding/digestion.
