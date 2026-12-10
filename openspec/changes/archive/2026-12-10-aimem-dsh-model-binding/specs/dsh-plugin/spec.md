# Delta Spec: DSH Plugin

## REMOVED Requirements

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

## ADDED Requirements

### Requirement: Owner-Only Digest Preferences
The plugin MUST expose `aimem/admin` to the owner only and patch only the digest preference fields (`enabled`, `allowed_sources`, threshold) without materializing unrelated configuration defaults. The model route MUST NOT be part of any aimem configuration.

#### Scenario: Non-owner is rejected
- **WHEN** a non-owner peer calls `aimem/admin`
- **THEN** the gateway rejects the call before the handler (a direct handler call also returns `forbidden`), and no Python process starts.

#### Scenario: Preference save does not authorize sources
- **WHEN** `saveLlm` runs on a home whose `config.json` has no `sources` declaration
- **THEN** the file gains only `llm` and `auto_promote_threshold`, and `load_local()` still limits sources to `dsh`.

#### Scenario: Empty allowlist means no outbound
- **WHEN** `saveLlm` stores `allowed_sources: []`
- **THEN** status returns `[]`, the panel renders the DSH-only checkbox unchecked, and no collected source may be sent to the model.

#### Scenario: Model fields are rejected
- **WHEN** `saveLlm` carries `provider`, `model`, `base_url`, or `api_key`
- **THEN** the host returns `invalid_request` listing those fields and leaves `config.json` unchanged.

#### Scenario: Legacy model fields are cleared
- **WHEN** an existing `config.json` still holds `llm.provider`, `llm.model`, `llm.base_url`, or `llm.api_key` and the owner saves preferences
- **THEN** those keys are removed from the file and the remaining `llm` keys are preserved.

#### Scenario: Invalid preference is rejected
- **WHEN** `saveLlm` names an unsupported source, omits `enabled`, or sets a threshold outside 0–1
- **THEN** the host rejects the request and leaves `config.json` unchanged.

### Requirement: DSH Model Binding
Every digest and extraction model call MUST go through the harness LLM service on the DSH-selected model: the host MUST resolve the current selection at call time, and aimem MUST NOT store, request, or report any provider endpoint or credential.

#### Scenario: Panel shows the DSH model only
- **WHEN** the owner opens the memory panel
- **THEN** the LLM section renders the current `provider / model` as read-only metadata and offers no provider, model, base URL, or API key input.

#### Scenario: Model switch needs no aimem change
- **WHEN** the DSH model selection changes between two digests
- **THEN** the next digest calls the new model with no aimem configuration change, and each recorded conclusion carries the model tag that produced it.

#### Scenario: Bridge refuses outsiders
- **WHEN** a request reaches the loopback bridge without the per-process bearer token or from a non-loopback peer
- **THEN** the bridge rejects it and never calls the model.

#### Scenario: No credential in status or config
- **WHEN** status is read and a digest completes
- **THEN** neither the status payload nor `config.json` contains a base URL, API key, or provider/model field written by aimem.

#### Scenario: Degrade without the bridge
- **WHEN** the host exposes no LLM service, or the selected route fails
- **THEN** the digest reports `llm.status=disabled` with a machine code, the rule pipeline and local vectors still complete, and no conclusion is fabricated.

## MODIFIED Requirements

### Requirement: Guided LLM Tool
The MCP server MUST expose `configure_llm` so the guided flow can enable or disable digestion, constrain which sources may be sent, and set the promotion threshold after explicit owner consent; it MUST NOT accept a model route, because the model follows the DSH selection.

#### Scenario: Guided flow configures the model
- **WHEN** the owner answers the interview and calls `configure_llm(enabled=true, allowed_sources=["dsh"])`
- **THEN** the same validated write path persists the preference block and reports the resulting settings with the DSH-selected model, and no per-call model override is accepted.

#### Scenario: Model arguments are not offered
- **WHEN** the tool description and schema are read
- **THEN** they expose no provider or model parameter and state that the model follows the DSH selection.
