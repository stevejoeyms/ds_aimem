## ADDED Requirements
### Requirement: Bounded mailbox history
History batches MUST respect configured folder identities and budgets and never advance through failed scans.
#### Scenario: AC-03 Incomplete scan
- **WHEN** a window fails or is truncated
- **THEN** work remains resumable without silently skipping mail
### Requirement: Runtime and receipt visibility
The plugin MUST report changed worker code and preserve the last mail segment during passive sync.
#### Scenario: AC-04 Worker files changed
- **WHEN** disk code differs from the startup fingerprint
- **THEN** status signals restart without restarting automatically

## MODIFIED Requirements
### Requirement: Model Fact Promotion on Sync
Sync MUST keep the default 0.9 model confidence rule and allow opt-in audited quality scoring of model candidates only. Neither path may revive rejected or retracted facts.
#### Scenario: AC-05 Default policy
- **WHEN** model candidates score 0.9 and 0.89 confidence under default settings
- **THEN** only the first becomes active
#### Scenario: AC-06 Quality policy
- **WHEN** an owner enables quality decisions
- **THEN** strong model candidates become active, weak ones expire after a grace period, low quality ones are rejected and non-model candidates remain untouched
#### Scenario: AC-07 Preview
- **WHEN** quality decisions are previewed
- **THEN** no rows or journal entries change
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
