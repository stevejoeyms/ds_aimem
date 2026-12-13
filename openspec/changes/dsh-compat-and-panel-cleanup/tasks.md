# Tasks: dsh-compat-and-panel-cleanup

Impact Categories: `ui-ia`, `cross-repo`

## Adversarial & Boundary Test Matrix
1. **Classic Script Execution & Parity**: Load `dsh-plugin/client.js` directly in a VM classic-script context with React-only seed, assert `client.js` === `client.cjs`, `exports["./client"]` & `exports["./client.js"]` equal `"./client.js"`, and `__ModuleLoader__.load` registers both panel slots and `@aimem`.
2. **Engine Semver Compatibility**: Assert `package.json` `engines.dsh` satisfies both `0.2.2-rc.5` and `0.3.0-rc.1` under standard semver rules.
3. **No Per-Source Outbound Checkboxes**: Assert rendered `MemoryPanel` contains zero `允许将 .* 会话发送给消化模型` labels even when `summary_sources` includes `claude_code` or `codex`.
4. **Empty Allowlist Never Silently Expanded**: When `allowed_sources` is `[]` (explicitly refused or unset) and the owner checks `启用 LLM 消化` or changes `model` and saves, `saveLlm` MUST NOT send `allowed_sources` or `allow_dsh`, `config.json` keeps `allowed_sources: []`, and `extraction_policy.allows()` returns `False` for `dsh`, `email_outlook`, and `generic_xlsx`.
5. **Non-Empty Allowlist Preserved on Model/Enable Save**: When `allowed_sources` is `["dsh", "claude_code"]`, saving `enabled` or `model` omits `allowed_sources` / `allow_dsh` and leaves `["dsh", "claude_code"]` intact.
6. **Hard-Deny Sources Never Authorized**: Assert `email_outlook` and `generic_xlsx` are rejected by `aimem-admin.js` / `admin_set_llm` (`unsupported_source`) and denied by `extraction_policy.allows()`.
7. **Read-Only Scope & Legacy Fallback**: Assert `记忆范围与同步` renders collection sources, Outlook `selected_folders`/`history`, `incremental_ai`, `summary_since`, and outbound allowlist status cleanly, and falls back gracefully when fields are absent.

## Implementation Steps
- [x] 1. Update `dsh-plugin/package.json`, `dsh-plugin/locale/{zh,en}.json`, `dsh-plugin/build_release.py`, `pyproject.toml`, `src/aimem/__init__.py`.
- [x] 2. Update `dsh-plugin/plugin_runtime.py` (`_digest_prefs` `summary_since`, `outlook.selected_folders`, version `0.1.30`).
- [x] 3. Update `dsh-plugin/client.cjs` and sync `dsh-plugin/client.js`.
- [x] 4. Update `dsh-plugin/client.test.cjs`, `dsh-plugin/test_plugin_runtime.py`.

## Verification Gates
- **Cross-Platform Core Gate**:
  - `node --test dsh-plugin/*.test.cjs dsh-plugin/*.test.mjs`
  - `python3 -B -m unittest discover -s dsh-plugin -p "test_*.py" -v`
  - `openspec validate --all --strict`
- **Windows / DSH Packaging Gate**:
  - `dsh_package/scripts/assemble.py` check (`package/client.js` + `exports["./client"] == "./client.js"`) & live DSH Desktop panel screenshot check on Windows.
