# DSH Plugin Specification

## Purpose
Bridge `ds_aimem` into DSH Desktop as an MCP server, prompt preference injector, and document service.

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
