# Proposal: AIMEM Sidebar Panel and One-Click Digest Entries

## Threat Model & Scope

- **Threat Model**: **T1 single-user local trusted work environment** (one owner on a personal Windows machine; no multi-user or shared-session delegation).
- **In Scope**:
  1. Replace the hidden `/aimem-documents` slash input with a first-class left-sidebar panel, matching the Meeting Workspace entry pattern.
  2. Panel status area: conclusion memories, candidates, evidence, vector coverage, Outlook grant, last successful sync, unresolved conflicts — read-only, no sync side effects.
  3. Panel LLM area: enable switch, DSH provider, model, optional direct Base URL / API Key, auto-promotion threshold, DSH-only outbound allowlist, save action.
  4. `aimem/admin` owner-only RPC for `status` and `saveLlm`; Python `admin-status` / `admin-set-llm` subcommands; `configure_llm` MCP tool for the guided flow.
  5. Two digest entries that open a new conversation with the full instruction pre-filled: **初始化消化** (interview first, then execute) and **增量消化** (execute immediately, suitable as a scheduled-task prompt).
  6. Remove the `/aimem-documents` input source, its client chunks, and the document RPC host; keep `@aimem` as the explicit recall trigger.
- **Out of Scope**:
  - Automatic submission of the pre-filled prompt (the owner reviews and presses Enter).
  - Multi-user authorization, shared sessions, or remote access to the panel.
  - Changing the Outlook folder-boundary model, BGE runtime, or extraction ontology.
  - Reworking the 0.1.22 document worker/CLI; only the slash UI and its RPC host are removed.
