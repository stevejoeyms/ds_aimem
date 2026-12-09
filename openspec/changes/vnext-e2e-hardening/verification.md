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
## 3. Stage 2 Execution Record (2026-12-09, Windows x64 + DSH Desktop `0.2.2-rc.5`)

Candidate artifact `0.1.20` rebuilt from `a378733` (build recipe and raw numbers: [`e2e-windows-0.1.20.md`](./e2e-windows-0.1.20.md)).

| Check | Result | Evidence |
| --- | --- | --- |
| SC-07b hard kill (`taskkill /F`, n=5) | **PASS** | 5/5 zero orphans; child gone 15–24 ms |
| SC-07b during serve window (33.5 MB, LISTENING, n=2) | **PASS** | child gone 16 ms both runs; 0 leftovers |
| SC-07 graceful exit (n=2) | **PASS** | parent 0.221–0.238 s; child gone 18–87 ms |
| SC-09 `retry_after_ms` | **PASS** | return 1.087–1.467 s, `embedded=pending`, `retry_after_ms=2000` |
| SC-09 single instance | **PASS** | 5 ms sampling peak = 1; two spawns 25 ms apart, never overlapping |
| SC-09 catch-up inside `recall` | **PASS** | after crash: rows 0 → 1 during `recall`, and the memory is returned |
| Degrade on lock timeout | **PASS (slow)** | blocked 15.015 s then FTS fallback, 0 spawns — see F1 |
| Stage 1 gate re-run on the Windows package | 20/21 + node 5/5 | one env-dependent test assumption — see F2 |

Findings F1–F9 and copy-paste re-run commands: `e2e-windows-0.1.20.md` §6 / §7. **F1** (interactive `recall` can silently block 15 s) is the only item needing an owner decision; **F2** is a test-portability issue, not a product defect.

