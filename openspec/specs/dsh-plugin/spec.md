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

### Requirement: One-Click Digest Entries
The panel MUST provide 初始化消化 and 增量消化 actions that open a new conversation with the complete instruction pre-filled, without submitting it. Both instructions MUST be project-agnostic: they MUST NOT name a customer or project, hard-code a calendar date, clock time, absolute path, or shell command that the product does not ship.

#### Scenario: Initialize opens an interview prompt
- **WHEN** the owner clicks 初始化消化
- **THEN** a new session receives a prompt that reads the current snapshot, asks which sources, which Outlook backfill start, and whether to create a daily task, waits for numbered answers before syncing, and is not auto-submitted.

#### Scenario: Incremental opens an execution prompt
- **WHEN** the owner clicks 增量消化
- **THEN** the new draft instructs one `sync_now(include_outlook=true)`, one retry on `busy`, count-only reporting, and no task or configuration mutation.

#### Scenario: Prompts carry no project specifics
- **WHEN** either prompt is generated for any workspace
- **THEN** it contains no customer name, no fixed date such as a product launch or backfill start, no fixed schedule time, no absolute local path, and no shell command referencing plugin internals.

#### Scenario: Initialize still states the real constraints
- **WHEN** the initialize prompt describes Outlook backfill
- **THEN** it states that the start point is set by a local command and that each sync advances one folder by one day, without inventing a command name or promising that the agent can change it.

### Requirement: Slash Document Panel Removed
The plugin MUST NOT register a `/` input source or ship the document panel chunks/RPC host; `@aimem` MUST remain available.

#### Scenario: Only the @ source is registered
- **WHEN** the client plugin applies
- **THEN** exactly one input source (`@`) is registered and the packaged files contain no `client.document-panel.js` or `document-panel-host.js`.

### Requirement: Owner-Only Digest Preferences
The plugin MUST expose `aimem/admin` to the owner only and patch only the digest preference fields (`enabled`, `allowed_sources`, and an optional `model` pin) without materializing unrelated configuration defaults. The panel MUST NOT send `threshold`; `auto_promote_threshold` remains a file/CLI setting for the core rule pipeline. A pin is limited to provider/model names; endpoints and credentials MUST NOT be part of any aimem configuration.

#### Scenario: Non-owner is rejected
- **WHEN** a non-owner peer calls `aimem/admin`
- **THEN** the gateway rejects the call before the handler (a direct handler call also returns `forbidden`), and no Python process starts.

#### Scenario: Preference save does not authorize sources
- **WHEN** `saveLlm` runs on a home whose `config.json` has no `sources` declaration
- **THEN** the file gains only `llm`, any pre-existing `auto_promote_threshold` is left untouched, and `load_local()` still limits sources to `dsh`.

#### Scenario: Empty allowlist means no outbound
- **WHEN** `saveLlm` stores `allowed_sources: []`
- **THEN** status returns `[]`, the panel renders the DSH-only checkbox unchecked, and no collected source may be sent to the model.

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

### Requirement: DSH Model Binding
Every digest and extraction model call MUST go through the harness LLM service. The route MAY be pinned to any provider/model advertised by the DSH catalog, and otherwise follows the DSH current selection, resolved at call time. The panel MUST offer the DSH catalog as the only model source. aimem MUST NOT store, request, or report any provider endpoint or credential.

#### Scenario: Panel shows the DSH model only
- **WHEN** the owner opens the memory panel
- **THEN** the LLM section renders a model selector whose options come from the harness catalog plus one 「跟随 DSH 当前模型」 entry, and offers no base URL or API key input.

#### Scenario: Model switch needs no aimem change
- **WHEN** the DSH model selection changes between two digests while the pin is unset
- **THEN** the next digest calls the new model with no aimem configuration change, and each recorded conclusion carries the model tag that produced it.

#### Scenario: Bridge refuses outsiders
- **WHEN** a request reaches the loopback bridge without the per-process bearer token or from a non-loopback peer
- **THEN** the bridge rejects it and never calls the model.

#### Scenario: No credential in status or config
- **WHEN** status is read and a digest completes
- **THEN** neither the status payload nor `config.json` contains a base URL or API key, and the only model fields are the pin's provider/model names.

#### Scenario: Degrade without the bridge
- **WHEN** the host exposes no LLM service, or the selected route fails
- **THEN** the digest reports `llm.status=disabled` with a machine code, the rule pipeline and local vectors still complete, and no conclusion is fabricated.

#### Scenario: Catalog comes from the harness
- **WHEN** the panel requests the model list
- **THEN** the host answers from `ctx.llm.listProviders()` and `listModels(provider)`, reports the harness current selection separately, and lists nothing when the harness service is absent.

#### Scenario: Pinned route is used per call
- **WHEN** a digest runs with `llm.provider` and `llm.model` set
- **THEN** every bridge request carries that route, the response reports the same route, and the evidence tag and dedup hash use it.

#### Scenario: Malformed pin is refused
- **WHEN** a bridge request carries a `model` object whose provider or model is empty or contains characters outside the allowed shape
- **THEN** the bridge answers `invalid_model` and performs no model call instead of silently falling back.

#### Scenario: One broken catalog entry does not hide the rest
- **WHEN** one provider's `listModels` throws or exceeds the catalog timeout
- **THEN** the response keeps that provider with an error marker and empty model list while every other provider's models stay available.

### Requirement: Guided LLM Tools
The MCP server MUST expose `configure_llm` to enable or disable digestion, constrain which sources may be sent, and optionally pin the digest model to one `provider/model` route from the DSH catalog or clear the pin back to the DSH selection; it MUST expose `list_models` as a read-only catalog query. Neither tool may accept an endpoint, credential, or promotion threshold.

#### Scenario: Guided flow pins a model
- **WHEN** the owner answers the interview and calls `configure_llm(enabled=true, allowed_sources=["dsh"], model="deepseek-account/deepseek-flash")`
- **THEN** the validated write path stores `llm.provider` and `llm.model`, and status reports `model.source="configured"` with that route.

#### Scenario: Guided flow clears the pin
- **WHEN** `configure_llm(model="dsh")` runs
- **THEN** `llm.provider` and `llm.model` are removed and status reports `model.source="dsh"` with the harness selection.

#### Scenario: Catalog listing is read-only
- **WHEN** `list_models` is called
- **THEN** it returns the providers and models advertised by the harness catalog without starting a model call, writing configuration, or requiring an endpoint or key.

#### Scenario: Tool arguments carry no credential
- **WHEN** the tool descriptions and schemas are read
- **THEN** they expose no base URL or API key parameter and state that the model list comes from the DSH configuration.

#### Scenario: Promotion threshold is not a tool argument
- **WHEN** `configure_llm` is called with `auto_promote_threshold` or any unknown argument
- **THEN** the harness schema exposes no such parameter, the extra value is dropped before the tool runs, and no `auto_promote_threshold` is written; promotion stays fixed at the sync boundary.

### Requirement: Model Fact Promotion on Sync
Every `sync` MUST promote model-extracted candidates (`source_type` beginning `llm:`) whose self-reported `confidence` is at least 0.9 to `active`, at the end of the same sync, without requiring `digest`. Lower-confidence model candidates and non-model candidates MUST keep their current status.

#### Scenario: High-confidence model fact becomes active
- **WHEN** LLM extraction writes an `llm:` candidate with confidence 0.95 and a verbatim quote
- **THEN** the sync promotes it to `active`, and the next `recall` can return it as a conclusion.

#### Scenario: Low-confidence model fact stays a candidate
- **WHEN** LLM extraction writes an `llm:` candidate with confidence 0.5
- **THEN** it remains `candidate` and is not returned as an active conclusion.

#### Scenario: Non-model candidates are not promoted by sync
- **WHEN** a rule, email, or document candidate is waiting with status `candidate`
- **THEN** the plugin sync leaves its status unchanged, so an email review gate is not bypassed.

#### Scenario: Promotion is idempotent and retroactive
- **WHEN** sync runs again without new model tasks
- **THEN** already-active facts are unchanged, previously stuck `llm:` candidates that clear 0.9 are promoted, and rejected or retracted facts are never revived.
