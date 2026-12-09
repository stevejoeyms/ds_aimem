# Design: Windows E2E Hardening (`vnext-e2e-hardening`)

## 1. Windows Job Object for Hard-Kill Child Cleanup
- In `dsh-plugin/embedding_runtime.py`, on `os.name == "nt"`, maintain a module-level `_JOB_HANDLE` guarded by `_CHILDREN_LOCK`.
- `_ensure_kill_on_close_job()` uses `ctypes.windll.kernel32`:
  - `CreateJobObjectW(None, None)`
  - `SetInformationJobObject(job, JobObjectExtendedLimitInformation (9), &info, sizeof(info))` with `LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE (0x2000)`
- Immediately after `subprocess.Popen(...)` and `_ACTIVE_CHILDREN.add(child)` inside `_CHILDREN_LOCK`, call `_assign_child_to_job(child)`:
  - Calls `AssignProcessToJobObject(job, int(child._handle))`.
  - If any Win32 call fails or returns 0 (e.g., restricted nested-job policy), log nothing noisy / fail-safe and continue with `terminate_active_children()` as graceful fallback.
- When `python.exe` is terminated via `taskkill /F` (`TerminateProcess`), Windows closes `_JOB_HANDLE` and immediately terminates all assigned `llama-server.exe` children.

## 2. Serialized `recall` & Bounded `dsh_chat` Vector Catch-Up
- In `dsh-plugin/plugin_runtime.py`, `recall()` currently enters `local_embedding(self.cfg)` without `_get_embed_lock()`, allowing a second `llama-server.exe` to spawn concurrently with `remember()`'s background `_embed_one()` thread.
- Add `_acquire_embed_lock(timeout: float = 5.0)` context manager (`recall` currently calls it with `timeout=15.0`; Stage 2 measured this as a 15 s silent stall on the interactive path — see `e2e-windows-0.1.20.md` F1):
  - Attempts `_get_embed_lock().acquire(timeout=timeout)`.
  - If acquired, releases on exit; if timed out (e.g. a large initial `sync` is running), yields without raising so interactive `recall` never deadlocks or hangs indefinitely.
- Inside `recall()`'s `with embed_ctx:`, if `can_embed` and `(self.cfg.embedding or {}).get("base_url")`:
  - Call `_catchup_pending_remember_embeddings(self.cfg, self.conn, limit=10)`:
    - Queries up to `10` active rows where `source_type = 'dsh_chat'` and no valid `memory_embedding` row exists for the active `ep["space"]` / `dim` / `4 * dim`.
    - Calls `embed_memory(self.cfg, self.conn, mid, f"{subject} {predicate} {value}".strip())` per row (reusing the already-running `local_embedding` server!).
    - Wraps per-row embedding in `try/except Exception` so transient embedding errors never break `recall()`.

## 3. `remember()` `retry_after_ms` Hint
- When `remember()` sets `embedded_state = "pending"`, include `"retry_after_ms": 2000` in the returned dictionary (omitted when `"disabled"` or non-active).
