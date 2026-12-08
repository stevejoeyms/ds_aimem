# Delta Spec: DSH Plugin

## ADDED Requirements

### Requirement: Idle-Debounce Passive Background Sync
The DSH plugin MUST support idle-debounce incremental `sync_now(include_outlook=False)` triggered only when sources or unembedded active memories are dirty AND both MCP activity and source `mtime`s are quiescent for `AIMEM_IDLE_SYNC_SECONDS`, gated by `AIMEM_IDLE_SYNC_COOLDOWN_MINUTES`. Sync runs MUST skip `local_embedding` when disabled or when no unembedded active local-BGE rows exist, and join cleanly on shutdown.

#### Scenario: Idle sync fires only after dual-signal quiescence when dirty
- **WHEN** `memory` has unembedded active rows or a configured source file is modified, and both MCP activity and source file `mtime`s remain quiet past `AIMEM_IDLE_SYNC_SECONDS` outside `AIMEM_IDLE_SYNC_COOLDOWN_MINUTES`
- **THEN** the idle monitor runs `sync_now(include_outlook=False)` once in the background and respects the idle cooldown on subsequent polls.

#### Scenario: Active source writes suppress idle sync
- **WHEN** a configured source file `mtime` is newer than `now - AIMEM_IDLE_SYNC_SECONDS`
- **THEN** the idle monitor MUST NOT start `sync_now` even if no MCP tools were called.

#### Scenario: No-op and disabled embedding guards
- **WHEN** `_sync_and_record` runs with zero unembedded active rows under local BGE, or with embedding disabled
- **THEN** `local_embedding` is NOT spawned, and `vector_index_ready` is `true` for cached local BGE or `false` when disabled.

### Requirement: Model-Side `@aimem` and Implicit Continuity Recall Guidance
The DSH MCP server `instructions`, `recall`, and `remember` tool descriptions MUST explicitly document `@aimem` interpretation, implicit continuity/project-context `recall` triggers, and project `scope` usage in `remember`, without injecting raw `memory` facts or session summaries into `prompt-preferences.json` or `systemPrompt.context`.

#### Scenario: Prompt preference isolation preserved
- **WHEN** `remember` or `sync_now` runs with project facts, decisions, or session logs
- **THEN** `prompt-preferences.json` continues to contain only the closed 3-field preference directives (`language`, `verbosity`, `answer_order`).
