# DSH Plugin Specification

## Purpose
Bridge `ds_aimem` into DSH Desktop as an MCP server, prompt preference injector, and left-sidebar memory panel with owner-only configuration.

## Requirements

### Requirement: Owner-Configured Outlook Folder Boundary
Outlook ingestion and live email access MUST be restricted to folders explicitly configured by the owner via `configure_sources`.

#### Scenario: Unconfigured Outlook read blocked
- **WHEN** `sync_now` or email tools run without owner-configured Outlook folders
- **THEN** no Outlook folders are scanned or ingested.

### Requirement: Per-Turn Preference Injection
`index.js` MUST inject `aimem:preferences` from `prompt-preferences.json` into `systemPrompt.context`.

#### Scenario: Preferences injected into system prompt
- **WHEN** `prompt-preferences.json` contains active preference fields
- **THEN** `preferenceContext()` formats and attaches them to the DSH system prompt.

### Requirement: Sidebar Memory Panel
The DSH client plugin MUST register a left-sidebar entry (`sidebar.panellist`, id `aimem`) and a matching main panel (`main`, key `aimem`), rendered only from the client seed module table.

#### Scenario: Panel appears without htm
- **WHEN** the client plugin is loaded with a require table that provides `react` and rejects every other specifier
- **THEN** `apply()` registers both slots and no `htm` module is requested.

#### Scenario: Status is read-only
- **WHEN** the panel opens and requests `aimem/admin` status
- **THEN** the host reads SQLite in read-only mode, returns counts and the last receipt, and performs no sync or mail access.

### Requirement: Owner-Only LLM Configuration
The plugin MUST expose `aimem/admin` to the owner only and patch only the validated LLM fields (`enabled`, `provider`, `model`, `base_url`, `api_key`, `allowed_sources`, threshold) without materializing unrelated configuration defaults.

#### Scenario: Non-owner is rejected
- **WHEN** a non-owner peer calls `aimem/admin`
- **THEN** the gateway rejects the call before the handler (and a direct handler call also returns `forbidden`), and no Python process starts.

#### Scenario: LLM save does not authorize sources
- **WHEN** `saveLlm` runs on a home whose `config.json` has no `sources` declaration
- **THEN** the file gains only `llm` and `auto_promote_threshold`, and `load_local()` still limits sources to `dsh`.

#### Scenario: Empty allowlist means no outbound
- **WHEN** `saveLlm` stores `allowed_sources: []`
- **THEN** status returns `[]`, the panel renders the DSH-only checkbox unchecked, and no collected source may be sent to the model.

#### Scenario: Invalid payload is rejected
- **WHEN** `saveLlm` enables extraction without a model, names an unsupported source, or sets a threshold outside 0–1
- **THEN** the host rejects the request and leaves `config.json` unchanged.

#### Scenario: Secret is never read back
- **WHEN** an API key is saved and status is requested
- **THEN** status reports `has_api_key:true` and never contains the key value.

### Requirement: One-Click Digest Entries
The panel MUST provide 初始化消化 and 增量消化 actions that open a new conversation with the complete instruction pre-filled, without submitting it.

#### Scenario: Initialize opens an interview prompt
- **WHEN** the owner clicks 初始化消化
- **THEN** a new session receives a prompt that requires four numbered questions before any sync, and the draft is not auto-submitted.

#### Scenario: Incremental opens an execution prompt
- **WHEN** the owner clicks 增量消化
- **THEN** the new draft instructs one `sync_now(include_outlook=true)`, one retry on `busy`, count-only reporting, and no task mutation.

### Requirement: Slash Document Panel Removed
The plugin MUST NOT register a `/` input source or ship the document panel chunks/RPC host; `@aimem` MUST remain available.

#### Scenario: Only the @ source is registered
- **WHEN** the client plugin applies
- **THEN** exactly one input source (`@`) is registered and the packaged files contain no `client.document-panel.js` or `document-panel-host.js`.

### Requirement: Guided LLM Tool
The MCP server MUST expose `configure_llm` so the guided flow can enable, disable, or retarget the extraction model after explicit owner consent.

#### Scenario: Guided flow configures the model
- **WHEN** the owner answers the interview and calls `configure_llm(enabled=true, provider=…, model=…, allowed_sources=["dsh"])`
- **THEN** the same validated write path persists the LLM block and reports the resulting settings.
