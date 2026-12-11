# DSH Plugin Specification Delta

## MODIFIED Requirements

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

## ADDED Requirements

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
