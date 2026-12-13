# Design: DSH 0.3 Compatibility & Memory Panel Cleanup

## 1. Threat Model & Invariants
- **T1 Boundary**: Single-owner local desktop; `aimem/admin` remains owner-only (`peer.principal.kind === 'owner'`).
- **Outbound Privacy Invariant**: `email_outlook` and `generic_xlsx` are hard-denied by `extraction_policy.py` and never in `ADMIN_SOURCES`. Panel `saveLlm` MUST NEVER silently expand `allowed_sources: []` or mutate `allowed_sources`; it sends only `{ enabled, model }`.
- **Classic Script Entry Invariant**: `dsh-plugin/client.js` and `dsh-plugin/client.cjs` MUST remain byte-identical; `package.json` `exports["./client"]` and `exports["./client.js"]` MUST both point to `"./client.js"`, and `build_release.py` MUST pack `client.js`.

## 2. Packaging & Compatibility Changes
- `dsh-plugin/package.json`:
  - Add `"engines": { "dsh": ">=0.2.2-rc.5 || >=0.3.0-rc.1" }` so standard npm semver satisfies both `0.2.2-rc.5` and `0.3.0-rc.1` (and stable `0.3.x`).
  - Set `"exports["./client"]": "./client.js"` and `"exports["./client.js"]": "./client.js"`.
  - Include `"client.js"` in `"files"` alongside `"client.cjs"`.
  - Bump version to `0.1.30` across `package.json`, `pyproject.toml`, `src/aimem/__init__.py`, and `plugin_runtime.py` `admin_status()`.
- `dsh-plugin/build_release.py`: add `'client.js'` to `files` and assert `client.js` matches `client.cjs` byte-for-byte.
- **Install Page Copy**: Simplify `package.json` `description` and `locale/{zh,en}.json` `meta.description` to usage-only instructions (`本地记忆` / `Memory`, 「记住…」, `@aimem`).

## 3. Panel UI/UX & Scope Readout
- **Read-Only Scope Summary (`记忆范围与同步`)**:
  - `plugin_runtime.py` `_digest_prefs(cfg)` adds `"summary_since": llm.get("summary_since")`; `admin_status()` adds `"selected_folders": len(scope.get("folders") or [])` when `email.memory_scope` is a dict.
  - `MemoryPanel` renders a compact read-only「当前记忆范围」block inside `记忆范围与同步` separating:
    1. 采集来源 (`status.sources`, or `DSH 会话（默认）` if unset).
    2. 邮件范围 (`status.outlook.selected_folders` / `folders` + `history` mode/days/since, or `未授权`).
    3. 总结策略 (`incremental_ai`, `summary_since` boundary if set, and `allowed_sources` outbound status).
  - Fallback: when `summary_since` or `selected_folders` is absent (older runtime), UI displays `未记录 / 未知` without error.
- **Simplified `LLM 消化` Card (`LlmForm`)**:
  - Order: `启用 LLM 消化` checkbox first -> `消化模型` selector + `刷新列表` -> read-only outbound note when `allowed_sources` is empty -> `保存配置` button.
  - Remove per-source checkboxes (`允许将 DSH 会话发送给消化模型`, `允许将 <other> 会话发送给消化模型`).
  - Save payload sends strictly `{ enabled: form.enabled, model: splitRoute(form.modelKey) }` (omitting `allowed_sources` and `allow_dsh`), preserving any existing `llm.allowed_sources` (including `[]`).

## 4. Ordering with `simplify-memory-onboarding`
- `dsh-compat-and-panel-cleanup` supersedes the per-source checkbox expectation in `Owner-Only Digest Preferences` (`Empty allowlist means no outbound`) and should be archived after `simplify-memory-onboarding` (or with its `Owner-Only Digest Preferences` delta merged).
