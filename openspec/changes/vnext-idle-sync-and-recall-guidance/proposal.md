# Proposal: Idle-Debounce Incremental Sync & Recall Guidance

**Threat Model:** T1 Single-user local trusted work environment (`ds_aimem` + DSH Desktop).

## Why
1. Currently `maybe_start_passive_sync` only runs once at MCP server startup (24h cooldown). During long-running DSH sessions, new `remember`ed items remain unembedded and new DSH chat turns remain un-ingested until the next day/restart.
2. Users expect ChatGPT-like continuity across consecutive chats. However, auto-injecting raw `memory` rows or session summaries into `systemPrompt.context` (`prompt-preferences.json`) would break the typed-3-field schema v2 invariant, leak Outlook/regex-matched/cross-project facts into unrelated prompts, and bust prompt caches.
3. Meanwhile, `@aimem` (`client.cjs`) has no model-side guidance, and `tool_recall` docstrings only mention explicit back-references (`"上次"` / `"之前"`), causing missed recalls on implicit continuity queries.

## What Changes
1. **Idle-Debounce Incremental Sync (`dsh-plugin/plugin_runtime.py`)**: Add a dual-signal quiescence monitor (MCP inactivity + `cfg.sources` file `mtime` quiescence + dirty pre-check) with decoupled cooldown (`AIMEM_IDLE_SYNC_SECONDS`, `AIMEM_IDLE_SYNC_COOLDOWN_MINUTES`), lazy `local_embedding` spawn in `_sync_and_record`, and clean shutdown on MCP exit.
2. **Model-Side `@aimem` & `recall`/`remember` Guidance (`dsh-plugin/plugin_runtime.py`)**: Update `FastMCP(instructions=...)`, `tool_recall`, and `tool_remember` descriptions to interpret `@aimem`, handle implicit continuity/project-context queries, and populate `scope` for project-specific memories.

## Out of Scope
- Auto-injecting raw `memory` facts/decisions, Outlook data, or session summaries into `prompt-preferences.json` or `systemPrompt.context`.
- Pure MCP-tool-only idle timers (blind to non-MCP chats).
- Automatic `digest()` conflict adjudication during idle sync.
