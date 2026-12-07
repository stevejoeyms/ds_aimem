# Tasks: vNext Chat Memory, Hybrid Recall & Passive Sync

## 1. Implementation Tasks
- [x] **1.1 Fail-closed journal**: Remove `except Exception: pass` in `src/aimem/ledger.py:MemoryStore._log_event()` and add regression test.
- [x] **1.2 High-confidence `llm_extract` promotion**: Update `src/aimem/scheduler.py:digest()` to promote `llm:*` candidates with `confidence >= 0.9` and add regression test.
- [x] **1.3 Source/thread deduplication & KG neighborhood fusion**: Add `source_id` deduplication in `src/aimem/retrieval.py` / `dsh-plugin/plugin_runtime.py` and fuse 1–2 hop `memory_graph` neighbors via RRF.
- [x] **1.4 Instant `remember` tool**: Implement `remember` in `dsh-plugin/plugin_runtime.py` (SQLite + `memory_fts` + `preferences.write` on preference kind/key, no BGE call).
- [x] **1.5 Digested Outlook recall, `memory_graph`, BGE `semantic` wiring & MCP annotations**: Enable `register_email_recall=True` and `memory_graph(evidence_only=True)` in `dsh-plugin/plugin_runtime.py`, wire lazy local BGE `semantic` fallback with silent FTS5 degradation, and add `readOnlyHint` annotations.
- [x] **1.6 Passive background sync**: Add throttled/non-blocking passive `sync_now` scheduler hook in `dsh-plugin/plugin_runtime.py`.
- [x] **1.7 Docs & Gate cleanup**: Remove dangling `docs/MEMORY-BACKLOG.md` reference in `dsh-plugin/README.md` and document Cross-Platform Core Gate vs Windows/DSH/Local-BGE Gate.

## 2. Adversarial Test Matrix (3–8 Cases)
1. **Journal write failure**: External `journal` raises `OSError` during `retract()` -> exception propagates (fail-closed), not swallowed.
2. **Low-confidence LLM candidate**: `llm:test` candidate with `confidence=0.89` stays `candidate` after `digest()`, while `0.90` promotes to `active`.
3. **Tombstone protection on `remember`**: Calling `remember` for a previously `retracted` deterministic memory ID does not silently resurrect it (or handles tombstone safely).
4. **BGE server unavailable during `recall`**: `semantic` callback raises `ConnectionError` / `RuntimeError` -> `recall` degrades cleanly to FTS5/literal results without crashing.
5. **Duplicate `source_id` flooding**: 5 chunks from the same `source_id` + 2 from distinct sources -> Top-3 returns distinct sources rather than 3 from the same source.
6. **Passive sync cooldown & concurrency**: Concurrent or within-cooldown passive sync triggers do not spawn overlapping `sync_now` runs.

## 3. Verification Gates
- **Stage 1 (Cross-Platform Core Gate)**:
  - `PYTHONPATH=src python3 -B -m unittest discover -s src/aimem/tests -q` (excluding Windows/local-socket-only cases on macOS sandbox, or documenting exact environment skips).
  - `node --test dsh-plugin/*.test.*` (where `jsdom` is installed, or targeted JS tests).
  - `openspec validate vnext-chat-memory-sync`
- **Stage 2 (Windows / DSH / Local-BGE Gate)**:
  - Verify `plugin_runtime.py` MCP registration, `remember`, `recall` with `llama-server.exe` + `bge-small-zh-v1.5-q8_0.gguf`, and `email_evidence_recall` on Windows x64 + Python 3.12 (documented if executed off-host).

## 4. Current Status & Remaining Open Items
- **Implemented & Verified (on macOS dev environment, branch `feat/vnext-openspec`)**:
  - Core ledger fail-closed journal (`src/aimem/ledger.py`), high-confidence (`>= 0.9`) `llm:*` promotion in `digest()` (`src/aimem/scheduler.py`), `source_id` deduplication (`src/aimem/retrieval.py`), `readOnlyHint` + `memory_graph` gating (`src/aimem/mcp_server.py`).
  - DSH plugin `remember`, hybrid `recall` (FTS5 + local BGE semantic + 1–2 hop KG RRF fusion + `source_id` dedup + silent FTS5 fallback), `memory_graph(evidence_only=True)`, `email_evidence_recall`, ephemeral BGE runtime config restoration (`dsh-plugin/embedding_runtime.py`), and startup passive daily sync (`maybe_start_passive_sync`, 24h cooldown, `include_outlook=False`).
  - Independent 1+1 blind review completed and findings resolved; `openspec validate vnext-chat-memory-sync` passes.
- **Remaining Unclosed / Off-Host Verification Items**:
  1. **Windows x64 + DSH Desktop Stage 2 E2E Gate (Not yet executed on target host)**:
     - End-to-end verification in DSH Desktop (`0.2.2-rc.5` / Python 3.12 on Windows x64) of MCP tool discovery (`remember`, `recall`, `memory_graph`, `email_evidence_recall`), real `llama-server.exe` + `bge-small-zh-v1.5-q8_0.gguf` embedding runtime, and Outlook COM folder selection + digested email recall.
  2. **Stage 1 Environment-Specific Skips on macOS Sandbox (Re-verify on Windows/CI)**:
     - `src/aimem/tests/test_evidence_retrieval.py` (2 pre-existing `sqlite3.OperationalError: Error creating function` errors on macOS Python 3.13).
     - `test_document_directory.py` / `test_document_local_worker.py` (macOS `/var -> /private/var` symlink differences).
     - `test_local_embed.py` (sandbox blocks localhost socket binding).
     - `dsh-plugin/document-panel.test.cjs` (requires `jsdom` package).
  3. **Deferred / Optional Future Enhancements (Out of current vNext scope)**:
     - **Session Idle-Debounce Passive Sync**: Currently passive sync runs once per DSH MCP startup with a 24h cooldown (`AIMEM_PASSIVE_SYNC_INTERVAL_HOURS=24`), paired with instant `remember` in-chat and explicit `sync_now` / DSH Regular. Adding an in-session inactivity timer (`threading.Timer` reset on `remember`/`recall`) is deferred until real-world DSH long-session usage shows a need.
     - **OpenSpec Archive (`openspec archive vnext-chat-memory-sync`)**: Run after Stage 2 Windows/DSH acceptance passes.
