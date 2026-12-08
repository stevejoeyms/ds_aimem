# Design: Idle-Debounce Incremental Sync & Recall Guidance

## Threat Model & Invariants
- **T1 Single-user local trusted environment.**
- **Invariant 1 (Schema v2 Preference Isolation):** `prompt-preferences.json` and `index.js` `aimem:preferences` MUST remain strictly the 3 typed preference fields (`language`, `verbosity`, `answer_order`), never raw facts, decisions, Outlook rows, or session excerpts.
- **Invariant 2 (No No-Op `llama-server.exe` Spin-Up):** `_sync_and_record()` MUST NOT start `local_embedding(cfg)` when `ep is None` (disabled) or when `ep.get("local")` has 0 unembedded/invalid `active` rows in `memory_embedding`.
- **Invariant 3 (Dual-Signal Quiescence):** Idle sync MUST NOT fire during active non-MCP DSH chat turns; it requires BOTH MCP inactivity (`>= idle_seconds`) AND source file `mtime` quiescence (`>= idle_seconds`, across all discovered source files) plus a dirty condition.
- **Invariant 4 (Clean Child Process Shutdown):** `IdleSyncMonitor` and `maybe_start_passive_sync` threads MUST be `daemon=True`, check `stop_event` before starting sync/embedding, and be joined with a bounded timeout in `main()`'s `try ... finally` on stdin EOF so `local_embedding` terminates `llama-server.exe` cleanly.

## SSOT & Consumers
- **Source discovery & fingerprints:** `aimem.extract.registry.{discover_files, file_fingerprint}` (SSOT; `dsh`/`kiro` key by session directory).
- **Embedding endpoint & cache validity:** `aimem.embed._ep(cfg)` (SSOT; `local-bge` keys by `ep["space"]`, `ep["dim"]`, `length(vec) = 4 * dim`).
- **Project scope naming:** `aimem.extract.base.scope_from_path` (project folder basename or `"global"`).
- **MCP surface (`create_server(api=None)`):** all 10 tools (`status`, `email_search`, `email_read`, `email_ingest`, `email_evidence_recall`, `memory_graph`, `configure_sources`, `sync_now`, `remember`, `recall`) record MCP activity via `_record_mcp_activity()`.

## Architecture & Module Boundaries
1. **Pre-Schema Safe Dirty & Embedding Checks (`dsh-plugin/plugin_runtime.py`)**:
   - `_has_unembedded_active(cfg)`: if `not Path(cfg.db_path).exists()`, return `False` without creating DB. Check `ep = embed._ep(cfg)`: if `None`, return `False`; inspect `sqlite_master` for `memory` and `memory_embedding`. For `ep.get("local")`, mirror `embed.build` `LEFT JOIN` (`e.model=? AND e.dim=? AND typeof(e.vec)='blob' AND length(e.vec)=?`). For remote `ep`, check `EXISTS (SELECT 1 FROM memory WHERE status='active')`.
   - `_check_idle_dirty(cfg)`: reads `files` (`path, size, mtime`) if DB and `files` table exist (read-only; never creates `memory.db`). Iterates `cfg.sources` via `discover_files` + `file_fingerprint` to compute `(is_dirty, max_source_mtime)` (falling back to `fp.stat().st_mtime` if `mtime == 0.0`), OR'd with `_has_unembedded_active(cfg)`.
2. **Idle Monitor & Locks (`dsh-plugin/plugin_runtime.py`)**:
   - Module-level `_PASSIVE_SYNC_LOCK = threading.Lock()` and leaf `_ACTIVITY_LOCK` guarding `_LAST_MCP_ACTIVITY_MONO` (initialized to `time.monotonic()` at startup).
   - `IdleSyncMonitor(cfg_loader=..., interval_seconds=..., cooldown_minutes=..., poll_seconds=..., runner=...)`:
     - Reloads `cfg` via `cfg_loader()` each poll so live `configure_sources` changes take effect.
     - Env vars: `AIMEM_IDLE_SYNC_SECONDS` (default `180`, `<= 0` disables), `AIMEM_IDLE_SYNC_COOLDOWN_MINUTES` (default `30`, `<= 0` disables). Decoupled from `plugin_sync_receipt.last_success_at`.
     - Updates `last_idle_sync_mono` on every attempt (including `busy`/`partial`/exception) to prevent hot-retry loops.
3. **Lazy Embedding in `_sync_and_record()`**:
   - After `sync(cfg, ...)`, check `ep = embed._ep(cfg)`. If `ep is None`, skip `local_embedding` (`embedding={"status": "disabled"}`, `vector_index_ready=False`). Else if `ep.get("local")` and not `_has_unembedded_active(cfg)`, skip `local_embedding` (`embedding={"status": "ok", "count": 0, "new": 0}`, `vector_index_ready=True`). Otherwise run `with local_embedding(cfg): refresh_local_index(cfg)`.
4. **Model-Side Guidance (`create_server` in `dsh-plugin/plugin_runtime.py`)**:
   - Update `FastMCP(..., instructions=...)`, `tool_recall`, and `tool_remember` docstrings to interpret `@aimem`, trigger `recall` on implicit continuity/project-context questions (abstaining on generic chitchat/coding), and pass `scope` matching `scope_from_path` for project-scoped `remember` calls.

## Compatibility & Archive Order
- `AIMEM_IDLE_SYNC_SECONDS=0` or `AIMEM_IDLE_SYNC_COOLDOWN_MINUTES=0` disables idle sync.
- Archive `vnext-chat-memory-sync` before `vnext-idle-sync-and-recall-guidance` when merging into `openspec/specs/`.
