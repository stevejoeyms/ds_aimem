# Verification: dsh-compat-and-panel-cleanup

## 1. Cross-Platform Core Gate (Verified on macOS)
- `node --test dsh-plugin/*.test.cjs dsh-plugin/*.test.mjs`: **31 passed, 0 failed, 1 skipped** (`real runner reads status and writes the LLM block` skipped without live Windows runner env).
  - Includes `client.js` classic-script VM execution with React-only seed, byte-parity with `client.cjs`, `exports["./client"]` / `exports["./client.js"]` == `"./client.js"`, `engines.dsh` == `">=0.2.2-rc.5 || >=0.3.0-rc.1"`, `ScopeBox` read-only scope display, and zero per-source outbound checkboxes.
- `python3 -B -m unittest dsh-plugin/test_plugin_runtime.py -v`: **41 passed, 0 failed**.
- `openspec validate --all --strict`: **9 passed, 0 failed (9 items)**.
- `python3 integration/summary_host.py`: **PASS** (`2 routes, 4 model requests, 8 categories, 2 customers` against local DSH headless).

## 2. Independent Review Record (1+1, Codex `gpt-6.3-astra` medium)
- **Left-shift design review**: Caught 2 P1s (silent empty-allowlist expansion; `Owner-Only Digest Preferences` delta conflict) and 4 P2s (`semver` prerelease range, `client.js` VM execution test, scope readout accuracy, adversarial test coverage). All resolved in spec/design/tasks before coding.
- **Right-shift blind review Round 1**:
  - **P1** `client.cjs`: legacy `incremental_ai == null` defaulted to `仅本地处理` even though `scheduler.py:593` defaults `summary_incremental` to `True` -> fixed to reflect actual model/outbound state.
  - **P2** `client.cjs`: explicit `sources: []` rendered `DSH 会话（默认）` -> fixed to distinguish `[]` (`未选会话来源`) from missing `sources`.
  - **P2** `client.cjs`: Outlook `mode === 'all'` omitted `plan.from` floor -> fixed to display `全部历史（自 <from> 起）`.
- **Right-shift blind review Round 2 (locked-target)**: `未发现问题（LGTM）`.

## 3. Windows / DSH Packaging Gate (Remaining)
- Rebuild `@local/aimem-memory` `0.1.30` via `dsh_package/scripts/assemble.py` (verifying `package/client.js`, `exports["./client"] == "./client.js"`, and `engines.dsh`) and verify the updated `本地记忆` panel and plugin install description on Windows DSH Desktop before archiving.
