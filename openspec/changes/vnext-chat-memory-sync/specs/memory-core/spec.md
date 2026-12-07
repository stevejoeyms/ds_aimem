# Delta Spec: Memory Core

## ADDED Requirements

### Requirement: Fail-Closed External Journal Logging
`MemoryStore._log_event()` MUST NOT swallow exceptions raised by the external `journal` callback.

#### Scenario: Journal write failure aborts mutation
- **WHEN** `journal` raises an exception during `retract()`, `reject()`, or `supersede()`
- **THEN** the exception propagates to the caller instead of being silently ignored.

### Requirement: High-Confidence LLM Candidate Auto-Promotion
`scheduler.digest()` MUST promote `llm:*` candidates to `active` when `confidence >= 0.9` while keeping lower-confidence `llm:*` candidates in `candidate` status.

#### Scenario: High vs low confidence LLM candidate in digest
- **WHEN** `digest()` runs with one `llm:*` candidate at `confidence=0.92` and another at `confidence=0.75`
- **THEN** the `0.92` candidate becomes `active` and the `0.75` candidate remains `candidate`.

### Requirement: Top-K Source Deduplication in Recall
`recall_evidence` and chat `recall` MUST deduplicate results by `source_id` (or thread identifier) so a single source does not dominate Top-K slots.

#### Scenario: Multiple chunks from same source collapsed
- **WHEN** 5 matching evidence chunks share the same `source_id`
- **THEN** at most 1 representative hit per `source_id` is returned in the Top-K list when other sources exist.
