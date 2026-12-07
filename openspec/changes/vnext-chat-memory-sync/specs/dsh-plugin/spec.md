# Delta Spec: DSH Plugin

## ADDED Requirements

### Requirement: Instant Chat Memory Write Tool (`remember`)
The DSH MCP server MUST expose a `remember` tool that persists explicit user facts, decisions, or preferences into SQLite + `memory_fts` immediately without computing BGE embeddings synchronously, and refreshes `prompt-preferences.json` for preference updates.

#### Scenario: Instant remember writes memory and preference snapshot
- **WHEN** `remember(kind="preference", key="language", value="zh-CN", content="用户偏好中文回复")` is called
- **THEN** the memory is immediately queryable via `recall` and `prompt-preferences.json` is updated without invoking `llama-server`.

### Requirement: Read-Only Graph & Digested Email Recall in DSH Chat
The DSH MCP server MUST enable `email_evidence_recall` (or Outlook evidence recall in `recall`) for already-digested mail and expose `memory_graph` (`evidence_only=True`) with read-only MCP tool annotations.

#### Scenario: Digested Outlook email is recallable
- **WHEN** an Outlook email has already been ingested into `evidence`
- **THEN** `recall` / `email_evidence_recall` returns the matching evidence snippet without scanning unconfigured Outlook folders.

### Requirement: Passive Background Sync
The DSH plugin MUST support passive background execution of `sync_now` (throttled by interval/idle state) without requiring a manual frontend embedding button.

#### Scenario: Throttled passive sync skips recent run
- **WHEN** a passive background sync check runs within the configured cooldown interval since the last successful sync
- **THEN** it skips redundant `sync_now` execution.
