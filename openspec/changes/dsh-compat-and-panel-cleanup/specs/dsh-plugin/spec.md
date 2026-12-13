## ADDED Requirements

### Requirement: DSH 0.3 Client Entry and Engine Range
The plugin package MUST ship `client.js` at the package root (byte-identical to `client.cjs`), map both `exports["./client"]` and `exports["./client.js"]` to `"./client.js"`, include `client.js` in `files` and `build_release.py`, and declare `engines.dsh` compatible with both `0.2.2-rc.5` and `0.3.0-rc.1` (`>=0.2.2-rc.5 || >=0.3.0-rc.1`).

#### Scenario: Package exports and root client entry match DSH 0.3 loader
- **WHEN** `package.json`, `build_release.py`, and `client.js` are inspected and `client.js` is executed as a classic script
- **THEN** `exports["./client"]` and `exports["./client.js"]` equal `"./client.js"`, `client.js` matches `client.cjs` byte-for-byte, `engines.dsh` satisfies both `0.2.2-rc.5` and `0.3.0-rc.1`, and `__ModuleLoader__.load` registers the panel slots and `@aimem` source with React-only dependencies.

### Requirement: Usage-Focused Plugin Install Description
The plugin manifest and locale metadata MUST describe only how the user opens and uses the plugin (`本地记忆`, 「记住…」, `@aimem`) without internal implementation terms (`BGE`, `知识图谱`, `Harness`).

#### Scenario: Install metadata stays concise and usage-oriented
- **WHEN** `package.json` `description` and `locale/{zh,en}.json` `meta.description` are read
- **THEN** they instruct the user to open `本地记忆` / `Memory` and use 「记住…」 or `@aimem` in chat, and contain no internal architecture jargon.

### Requirement: Read-Only Memory Scope Summary in Panel
`MemoryPanel` MUST display a read-only summary of the active memory scope (configured collection sources, selected Outlook scope/history range, incremental AI setting, history boundary, and outbound allowlist status) inside `记忆范围与同步`.

#### Scenario: Scope configured via setup_memory is visible in panel
- **WHEN** `admin_status()` returns `sources`, `outlook` (`selected_folders`, `history`), and `llm` (`incremental_ai`, `summary_since`, `allowed_sources`)
- **THEN** `记忆范围与同步` renders collection sources, Outlook scope, summary policy, and outbound allowlist status separately and read-only, falling back cleanly when fields are absent.

## MODIFIED Requirements

### Requirement: Sidebar Memory Panel
The DSH client plugin MUST register a left-sidebar entry (`sidebar.panellist`, id `aimem`) and a matching main panel (`main`, key `aimem`), rendered only from the client seed module table. Inside `LLM 消化`, the panel MUST place the `启用 LLM 消化` toggle above the `消化模型` selector and MUST NOT render per-source outbound checkboxes (`允许将 ... 会话发送给消化模型`).

#### Scenario: Panel appears without htm
- **WHEN** the client plugin is loaded with a require table that provides `react` and rejects every other specifier
- **THEN** `apply()` registers both slots and no `htm` module is requested.

#### Scenario: Status is read-only
- **WHEN** the panel opens and requests `aimem/admin` status
- **THEN** the host reads SQLite in read-only mode, returns counts and the last receipt, and performs no sync or mail access.

#### Scenario: LLM form omits per-source outbound checkboxes and never mutates allowlist
- **WHEN** the owner views `LLM 消化` and clicks `保存配置` (whether `allowed_sources` is `[]` or `["dsh", "claude_code"]`)
- **THEN** no `允许将 ... 会话发送给消化模型` checkbox is rendered, and `saveLlm` sends only `{ enabled, model }`, omitting `allowed_sources` and `allow_dsh` so the existing allowlist is preserved.

### Requirement: Owner-Only Digest Preferences
The plugin MUST expose `aimem/admin` to the owner only and patch only the digest preference fields (`enabled`, `allowed_sources`, and an optional `model` pin) without materializing unrelated configuration defaults. The panel MUST NOT send `threshold`; `auto_promote_threshold` remains a file/CLI setting for the core rule pipeline. A pin is limited to provider/model names; endpoints and credentials MUST NOT be part of any aimem configuration.

#### Scenario: Non-owner is rejected
- **WHEN** a non-owner peer calls `aimem/admin`
- **THEN** the gateway rejects the call before the handler (a direct handler call also returns `forbidden`), and no Python process starts.

#### Scenario: Preference save does not authorize sources
- **WHEN** `saveLlm` runs on a home whose `config.json` has no `sources` declaration
- **THEN** the file gains only `llm`, any pre-existing `auto_promote_threshold` is left untouched, and `load_local()` still limits sources to `dsh`.

#### Scenario: Empty allowlist means no outbound
- **WHEN** `allowed_sources` is `[]` and the owner saves `enabled` or `model` from the panel
- **THEN** `saveLlm` does not send `allowed_sources` or `allow_dsh`, `allowed_sources` remains `[]`, the panel renders a read-only notice that no outbound sources are authorized, and no collected source may be sent to the model.

#### Scenario: Model fields are rejected
- **WHEN** `saveLlm` carries a top-level `provider`, `model`, `base_url`, or `api_key` field, or a `model` pin that is not `null` or `{provider, model}` strings
- **THEN** the host returns `invalid_request` and leaves `config.json` unchanged.

#### Scenario: Legacy model fields are cleared
- **WHEN** an existing `config.json` still holds `llm.base_url` or `llm.api_key` and the owner saves preferences
- **THEN** those keys are removed from the file and the remaining `llm` keys, including a valid pin, are preserved.

#### Scenario: Invalid preference is rejected
- **WHEN** `saveLlm` names an unsupported source, omits `enabled`, or includes a `threshold` key
- **THEN** the host rejects the request with `invalid_request` and leaves `config.json` unchanged.

#### Scenario: Model listing is owner-only and side-effect free
- **WHEN** the owner calls `aimem/admin` with `action: "models"`
- **THEN** the host returns the catalog without starting a Python process, running a sync, or writing configuration.
