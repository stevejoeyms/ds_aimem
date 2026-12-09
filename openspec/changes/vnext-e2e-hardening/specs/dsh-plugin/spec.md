# Delta Spec: DSH Plugin

## ADDED Requirements

### Requirement: Windows Job Object Hard-Kill Cleanup for Embedding Children
On Windows (`os.name == "nt"`), `local_embedding` MUST assign each spawned `llama-server.exe` child process to a Win32 Job Object configured with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` (with graceful fallback if OS policy rejects assignment), so hard-killing the MCP server (`taskkill /F`) leaves zero orphaned `llama-server.exe` processes.

#### Scenario: Job Object assignment succeeds on Windows child spawn
- **WHEN** `local_embedding` spawns a child process on Windows (`os.name == "nt"`)
- **THEN** the child handle is assigned to the `KILL_ON_JOB_CLOSE` Job Object before health polling, and failed assignment degrades safely without failing `local_embedding`.

### Requirement: Serialized Recall Embedding and `dsh_chat` Catch-Up
`recall` MUST acquire `_get_embed_lock()` with a bounded timeout before entering `local_embedding`, and MUST catch up bounded unembedded active `dsh_chat` (`remember`) rows inside the active embedding session before running semantic search. `remember` MUST return `retry_after_ms` whenever `embedded == "pending"`.

#### Scenario: `remember` returns `retry_after_ms` when async embedding is pending
- **WHEN** `remember` commits an active memory while embedding is enabled
- **THEN** the response includes `"embedded": "pending"` and `"retry_after_ms"` as a positive integer.

#### Scenario: `recall` serializes on embed lock and catches up pending `dsh_chat` memories
- **WHEN** `recall` runs with embedding enabled while an active `dsh_chat` memory lacks a `memory_embedding` row
- **THEN** `recall` acquires `_get_embed_lock(timeout=...)`, embeds the unembedded `dsh_chat` row(s) using the active endpoint before semantic search, and does not spawn a duplicate `llama-server.exe` concurrently with `remember`.
