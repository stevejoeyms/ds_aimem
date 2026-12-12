## ADDED Requirements
### Requirement: Safe ledger upgrade and ingestion
New ledger values and excerpts MUST redact recognized credentials before persistence. Initialization MUST support fresh and v4 databases and refuse future versions.
#### Scenario: AC-01 Replayed credential
- **WHEN** a recognized token is ingested twice
- **THEN** its masked value has a stable identity and does not expose the token in FTS
#### Scenario: AC-02 Upgrade
- **WHEN** a v4 ledger is opened twice
- **THEN** existing rows survive and quality columns exist once
