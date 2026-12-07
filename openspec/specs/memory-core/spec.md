# Memory Core Specification

## Purpose
Local personal memory ledger, extraction, digestion, graph, and hybrid retrieval backed by SQLite, FTS5, and optional local BGE embeddings.

## Requirements

### Requirement: External Journal Integrity
`MemoryStore` MUST record lifecycle mutations (`retract`, `reject`, `supersede`, etc.) to the configured external journal when `journal` is provided.

#### Scenario: Restore replays external journal
- **WHEN** `backup.restore()` runs with an external journal present
- **THEN** retracted/rejected/superseded states are replayed onto the restored SQLite database and the graph is rebuilt.

### Requirement: Verbatim Quote Anchoring for Automated Extraction
`llm_extract` and `kg_extract` MUST reject candidates whose `quote` is not a verbatim substring of the source evidence body.

#### Scenario: Hallucinated quote rejected
- **WHEN** an LLM extraction candidate provides a quote not present in the evidence body
- **THEN** the candidate is discarded before entering `memory` or `kg_edges`.

### Requirement: Typed Preference Snapshot
`preferences.py` MUST maintain `prompt-preferences.json` with `language`, `verbosity`, and `answer_order` fields derived from active preference memories.

#### Scenario: Preference written to snapshot
- **WHEN** an active preference memory is updated or rebuilt
- **THEN** `prompt-preferences.json` reflects the latest `language`, `verbosity`, and `answer_order` values.
