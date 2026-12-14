## ADDED Requirements
### Requirement: Confirm bounded Outlook initialization once
The plugin MUST allow local exact folder multi-selection and complete explicitly approved finite intake across bounded rounds without per-round user prompts.
#### Scenario: Multiple mail folders
- **WHEN** the owner checks folders and confirms
- **THEN** only checked identity-verified folders are granted, with no implicit descendants
#### Scenario: Cancel or invalid selection
- **WHEN** the owner cancels or a binding cannot be verified
- **THEN** no new grants or work are committed
#### Scenario: Resume a partial batch
- **WHEN** a time or window budget is reached or MCP restarts
- **THEN** resume pending work from durable progress under the same scope and cutoff
#### Scenario: Stop work
- **WHEN** cancelled, paused, repeatedly blocked or authorization changes
- **THEN** do not start another window under the old request
### Requirement: Explain actual intake
The plugin MUST distinguish current sync, historical mail receipt and initialization state and describe the mail argument structure.
#### Scenario: Idle sync
- **WHEN** an idle sync follows Outlook intake
- **THEN** label the trigger and show no Outlook read in that run
#### Scenario: Incorrect filters
- **WHEN** filters are misplaced
- **THEN** identify the required mail fields without exposing supplied values

## MODIFIED Requirements
### Requirement: Owner-Configured Outlook Folder Boundary
Outlook ingestion and live email access MUST remain restricted to exact owner-authorized folders. Only local selection can establish new bindings. Existing grants alone MUST NOT start an initialization job.
#### Scenario: Unconfigured Outlook read blocked
- **WHEN** sync or email tools run without owner-configured folders
- **THEN** no folders are scanned or ingested
#### Scenario: Daily use after import
- **WHEN** an import completes and startup, idle or default manual sync runs
- **THEN** no new Outlook reads are authorized by that import
