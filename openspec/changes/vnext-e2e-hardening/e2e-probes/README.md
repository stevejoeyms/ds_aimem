# Stage 2 E2E probes (`vnext-e2e-hardening`)

Evidence scripts for the Windows x64 run recorded in [`../e2e-windows-0.1.20.md`](../e2e-windows-0.1.20.md). They are intentionally standalone (stdlib only + the bundled `mcp` client) and print one JSON line per scenario.

| Script | Scenario | Output line |
| --- | --- | --- |
| `probe_sc07b_jobkill.py` | SC-07b hard kill at first sight of the child, n=`PROBE_N` | `SC07B {...}` |
| `probe_sc07b_jobkill_busy.py` | SC-07b hard kill `PROBE_HOLD` seconds into the child's life (0.3 s hits the 33.5 MB / LISTENING window) | `SC07B_BUSY {...}` |
| `probe_sc07_exit_modes.py` | SC-07 graceful (stdin close) vs hard, `PROBE_MODES` | `SC07_EXIT {...}` |
| `probe_sc09_hardening.py` | `retry_after_ms`, remember→recall serialization, crash + catch-up inside `recall` | `SC09 {...}` |
| `probe_sc09_locktimeout.py` | in-process: hold `_get_embed_lock()`, assert `recall` degrades instead of hanging forever | `SC09_LOCK {...}` |
| `probe_sc09_sync_overlap.py` | passive startup sync (with `PROBE_FILES` fake sessions) racing `remember`/`recall` | `SC09_OVERLAP {...}` |
| `probe_sc01_timeline3.py` | SC-01 regression: return time vs embedding row vs child lifetime | `SC01_TIMELINE {...}` |
| `probe_nochange_local_index.py` | SC-05 regression: no-change sync must not spawn `llama-server.exe` | one JSON object |

## Environment knobs

| Variable | Meaning |
| --- | --- |
| `PROBE_PKG` | candidate package dir (`plugin_runtime.py` + `vendor/` + `src/`). Defaults to `<PROBE_ROOT>/.aimem-e2e/stage-0.1.20/package`. |
| `PROBE_ROOT` | workspace root used for scratch dirs. Defaults to the script's `parents[1]`. |
| `PROBE_N` / `PROBE_WAIT` / `PROBE_HOLD` | repeat count / post-kill observation window / delay before kill. |
| `AIMEM_UPSTREAM_SOURCE` | source tree used by `probe_nochange_local_index.py` (`src/aimem` import path). |

## Prerequisites

1. Windows x64, Python 3.12 (tested with the DSH bundled `python.exe`), a rebuilt candidate package (see the record's §1).
2. `python -I -S -B <pkg>/plugin_runtime.py` must start on its own; probes set `AIMEM_HOME`/`DSH_HOME` to throw-away dirs.
3. `probe_nochange_local_index.py` needs `AIMEM_HOME` to already contain a `config.json` with `{"sources": {}}`; without it `Config.load()` falls back to the real machine's sources and syncs the developer's own history (this happened once during the run).

## Notes

- These scripts write scratch state under `<PROBE_ROOT>/.aimem-e2e/`; they are not part of the product.
- `probe_sc09_hardening.py` and `probe_sc09_locktimeout.py` use the packaged `vendor/mcp` client and the package's real `plugin_runtime`, so they exercise shipped code, not stubs.
- Keep the `(t, n)` process-count **events**, not just the aggregate: an earlier version of the sampler mis-derived `spawn_marks` and reported one spawn where there were two (see the record's §8 item 5).
