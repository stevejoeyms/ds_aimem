# Tasks: Idle-Debounce Incremental Sync & Recall Guidance

**Impact Categories:** `recovery-concurrency`, `local-runtime`

## 1. OpenSpec & Left-Shift Review
- [x] Author `proposal.md`, `design.md`, `specs/dsh-plugin/spec.md`, `tasks.md`
- [x] Run Left-Shift Design Review (Template A) and lock adversarial test matrix below

## 2. Adversarial & Boundary Test Matrix
1. **Dual-signal quiescence (`dsh` `.zstd` + pre-schema DB)**: Real `dsh` `*/session-*/session.v4.jsonl.zstd` dirty source + quiet MCP + active source `mtime` -> idle sync MUST defer; quiet both -> fires once. Missing DB / receipt-only pre-schema DB MUST NOT crash or create `memory.db`.
2. **Decoupled cooldown**: Startup `last_success_at` within 24h MUST NOT block idle sync; idle cooldown MUST block immediate re-fire.
3. **Disable switches**: `AIMEM_IDLE_SYNC_SECONDS=0` or `AIMEM_IDLE_SYNC_COOLDOWN_MINUTES=0` MUST prevent idle sync from firing.
4. **No-op & disabled embedding guards**: (a) 0 rows or active rows cached under `LOCAL_BGE_SPACE + model` (`dim=512`, valid blob) -> skips `local_embedding`, `vector_index_ready=True`; (b) wrong space or truncated blob -> invokes `local_embedding`; (c) `embedding.enabled=False` -> skips `local_embedding`, `vector_index_ready=False`.
5. **Clean shutdown**: Stopping `IdleSyncMonitor` while an in-flight `sync_now` runner is blocked on an event joins within bounded timeout without raising or re-firing; active `maybe_start_passive_sync` thread is also tracked and joined.
6. **Guidance & preference isolation**: `create_server()` `instructions`, `recall`, and `remember` docstrings mention `@aimem`, implicit continuity, and `scope`, while `prompt-preferences.json` remains strictly 3-field typed preferences.
7. **`remember`-only dirty trigger + error/busy cooldown + live config reload**: No source file changes, only `remember()` leaves an unembedded active row -> idle sync fires once after quiescence; failing/`busy` idle sync respects cooldown; live `cfg_loader` picks up new sources.

## 3. Implementation & Verification
- [x] Implement `_has_unembedded_active`, `_check_idle_dirty`, `IdleSyncMonitor`, lazy `local_embedding`, `create_server`, and MCP activity tracking in `dsh-plugin/plugin_runtime.py`
- [x] Add unit tests in `dsh-plugin/test_plugin_runtime.py` covering the 7-item adversarial matrix + probe-error recovery regression
- [x] **Cross-Platform Core Gate (Stage 1)**: Run `openspec validate vnext-idle-sync-and-recall-guidance --strict`, `aimem.tests` (28 tests OK), `dsh-plugin` Python tests (12 tests OK), and `node --test` (5 passed)
- [ ] **Windows/DSH/Local-BGE Gate (Stage 2 - off-host on macOS)**: Verify on Windows x64 + DSH Desktop + `llama-server.exe` + Harness Python 3.12, then archive `vnext-chat-memory-sync` followed by `vnext-idle-sync-and-recall-guidance`
- [x] Run Blind Review (Template B, 1+1) and resolve Round 1 P2 finding (Round 2 LGTM)
- [ ] Commit and push to `origin/feat/vnext-openspec`
