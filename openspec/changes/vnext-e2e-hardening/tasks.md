# Tasks: `vnext-e2e-hardening`

## Stage 1 (Code, Tests & Cross-Model Review)
- [x] 1.1 Merge/sync Windows x64 `0.1.19` E2E evidence (`e2e-windows-0.1.19.md`, `e2e-closure-0.1.19.md`, `verification.md`) onto `main`.
- [x] 1.2 Left-shift design review of `vnext-e2e-hardening`.
- [x] 1.3 Implement Windows `KILL_ON_JOB_CLOSE` Job Object attachment in `dsh-plugin/embedding_runtime.py`.
- [x] 1.4 Implement `_acquire_embed_lock(timeout=...)`, `_catchup_pending_remember_embeddings(...)`, and `retry_after_ms` in `dsh-plugin/plugin_runtime.py`.
- [x] 1.5 Add unit tests in `dsh-plugin/test_plugin_runtime.py` and run full Stage 1 test suites + `openspec validate vnext-e2e-hardening --strict`.
- [x] 1.6 Run cross-model blind review (`codex` quota-limited; independent `research` blind review completed LGTM) and resolve all P1/P2 findings.

## Stage 2 (Off-Host Windows x64 + DSH Desktop E2E)
- [x] 2.1 Run `vnext-e2e-hardening/verification.md` Stage 2 checks (`SC-07b` hard-kill Job Object + `SC-09` `remember`->`recall` catch-up & single-instance lock) on Windows x64 — **done 2026-12-09**: `SC-07b` 5/5 zero orphans (16–24 ms, incl. 33.5 MB/LISTENING window), `SC-09` pass (see `e2e-windows-0.1.20.md`; F1 open for owner).
- [ ] 2.2 Archive completed OpenSpec changes (`vnext-chat-memory-sync`, `vnext-idle-sync-and-recall-guidance`, `vnext-e2e-hardening`) — blocked on the owner decision for F1; `openspec` CLI is not installed on the Windows E2E host, so `openspec validate --strict` was not re-run there.
