# Verification Spec: `vnext-e2e-hardening`

## 1. Stage 1: Local Automated Gate (macOS / CI — Verified 2026-12-09)
1. `python3 -B -m unittest discover -s dsh-plugin -p "test_*.py" -v` — **21 tests, OK**
2. `PYTHONPATH=src python3 -B -m unittest aimem.tests.test_ledger aimem.tests.test_v11 aimem.tests.test_preferences -v` — **29 tests, OK**
3. `node --test dsh-plugin/client.test.cjs dsh-plugin/index.test.mjs` — **5 tests, 5 pass, 0 fail**
4. `openspec validate vnext-e2e-hardening --strict` — **valid**

## 2. Stage 2: Windows x64 + DSH Desktop Real E2E
### SC-07b: Hard-Kill (`taskkill /F`) Zero Orphan `llama-server.exe` via Job Object
- **Steps**: Start `plugin_runtime.py` on Windows x64, trigger `remember` so `llama-server.exe` is running, then run `taskkill /F /PID <python_pid>` (no `/T`).
- **Expected**: `llama-server.exe` terminates within 2 s via `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` (0 orphaned children).

### SC-09: `remember` `retry_after_ms` + `recall` Serialization & `dsh_chat` Catch-Up
- **Steps**:
  1. Call `remember(content="Project Nova uses DuckDB", kind="decision", scope="nova")` with local BGE enabled. Verify response includes `embedded="pending"` and `retry_after_ms=2000`.
  2. Simulate interrupted background embed (or call `recall("Nova database")` immediately while/after `remember` runs).
- **Expected**:
  1. At most 1 `llama-server.exe` process runs at any instant (`_get_embed_lock()` serialization).
  2. Any unembedded active `dsh_chat` row is embedded inside `recall`'s `local_embedding` session and returned in `recall`'s vector/memory results.
