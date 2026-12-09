# Change: Windows E2E Hardening for Embedding Lifecycle & Recall Catch-Up

## Why
The Windows x64 E2E evaluation on `0.1.19` (`e2e/win-x64-0.1.19-2026-12-09`, see `openspec/changes/vnext-idle-sync-and-recall-guidance/e2e-windows-0.1.19.md` §7) confirmed graceful shutdown is fixed on `main` (`ddc9fb6`/`ca6675a`), and surfaced 4 concrete remaining reliability gaps:
1. Hard kill (`taskkill /F` / crash) leaves `llama-server.exe` orphaned on Windows because Python `finally` blocks do not execute.
2. `remember()` returns `embedded="pending"` without a timing hint (`retry_after_ms`) for callers.
3. If the daemon `aimem-remember-embed` thread is interrupted before completion (or `recall()` runs immediately after `remember()`), `dsh_chat` memories lack vectors until the next full sync.
4. `recall()` opens `local_embedding()` without `_get_embed_lock()`, allowing concurrent `llama-server.exe` processes alongside `remember()`.

## What Changes
- **Windows Job Object (`dsh-plugin/embedding_runtime.py`)**: On `os.name == "nt"`, lazily create a Win32 Job Object configured with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` and assign each spawned `llama-server.exe` child handle to it (best-effort with safe fallback if OS policy denies assignment), eliminating orphan `llama-server.exe` processes even on `taskkill /F`.
- **Serialized `recall` + `dsh_chat` Catch-Up (`dsh-plugin/plugin_runtime.py`)**:
  - Acquire `_get_embed_lock()` (with bounded timeout so a long background sync cannot hang interactive `recall`) around `recall`'s `local_embedding` session, preventing concurrent `llama-server.exe` spawns with `remember`.
  - Inside `recall`'s active embedding session, catch up up to `limit=10` unembedded active `source_type='dsh_chat'` memories before `vector_search` / `memory_search` so immediate or post-crash `remember` facts are vector-searchable.
- **`remember` Timing Hint (`dsh-plugin/plugin_runtime.py`)**: Include `"retry_after_ms": 2000` in `remember()`'s response when `embedded == "pending"`.
- **Verification Alignment**: Add explicit Stage 1 unit tests and Stage 2 Windows E2E verification cases (splitting graceful vs hard-kill `SC-07` and verifying `recall` catch-up + single `llama-server.exe` serialization).

## Impact
- Affected files: `dsh-plugin/embedding_runtime.py`, `dsh-plugin/plugin_runtime.py`, `dsh-plugin/test_plugin_runtime.py`.
- Threat model: T1 single-user local trusted environment; read-only `recall` catches up only existing `active` `dsh_chat` memories already committed to SQLite, preserving `untrusted_source` isolation and `prompt-preferences.json` schema v2.
