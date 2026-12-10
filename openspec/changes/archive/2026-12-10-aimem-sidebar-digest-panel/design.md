# Design: AIMEM Sidebar Panel and One-Click Digest Entries

## 1. Core Invariants

1. **Seed-only client modules**: the DSH client loader only serves the platform seed table (`react`, `react/jsx-runtime`, `@deepseek-ai/cordis`, …). `htm` is NOT in that table. The panel MUST render with `React.createElement` from the `react` seed; a `require('htm')` makes `apply()` throw and silently removes both slots.
2. **Owner-only administration**: `aimem/admin` requires `peer.principal.kind === 'owner'` and live peer/request/lifetime signals; a non-owner receives `forbidden`.
3. **Read-only status**: `admin-status` opens SQLite with `?mode=ro`, never triggers sync, never touches Outlook, never creates a missing database.
4. **Narrow config write**: `admin-set-llm` rewrites only the `llm` block plus `auto_promote_threshold`, under the existing writer lock; keys are whitelisted and validated twice (Node + Python).
5. **No secret read-back**: status returns `has_api_key` only; the API key is never sent to the browser, logged, or returned by RPC.
6. **No implicit send**: both digest buttons only call `uiWorkspace.startSession(undefined, {prompt, whenDraftExists:'replace'})`. The owner reviews the draft and submits; the panel never calls submit.
7. **Slash removal is complete**: no `/` input source, no document panel chunks, no `aimem/documents` RPC; `@aimem` remains.

## 2. Data Flow

```
sidebar.panellist(id=aimem) ──▶ main(key=aimem) MemoryPanel
                                      │
                    ┌─────────────────┼──────────────────┐
                    ▼                 ▼                  ▼
             aimem/admin status  aimem/admin saveLlm   startSession(prompt)
                    │                 │                  │
             admin-status        admin-set-llm      new conversation draft
                    │                 │                  │
             SQLite mode=ro     config.json (llm)   owner reviews + Enter
```

- Client calls `ctx.connection.rpc.call('/api', 'aimem/admin', {args:{request}}, signal)`; `reply.value` is `{ok, result}`.
- Host service mirrors the removed `documentService` shape: `TypertRemoteService` with namespace `aimem` + method `admin`.
- Runner spawns bundled Python with `admin-status` / `admin-set-llm`, `shell:false`, `windowsHide`, a filtered environment, a 30 s deadline, and a 512 KB stdout cap.
- `admin-set-llm` accepts `enabled, provider, model, base_url, api_key, allowed_sources, threshold`. `api_key` is write-only.

## 3. Panel Information Architecture

- **Status**: 结论记忆 / 候选 / 证据 / 向量覆盖 / 邮件授权 / 待裁决冲突; last success, last error, backfill origin.
- **LLM**: enable, provider (datalist from DSH provider blocks), model, threshold, DSH-only checkbox, advanced direct endpoint.
- **Digest**: 初始化消化 (interview) and 增量消化 (execute); both pre-fill a new session.

## 4. Prompt Semantics

- **Initialize**: model first asks four numbered questions (sources; Outlook backfill origin; LLM on/off; daily task), waits for “开始”, then `configure_sources` → optional local backfill command → optional `configure_llm` → `sync_now(include_outlook=…)` → optional `schedule_create` → confirmation list.
- **Incremental**: no questions; one `sync_now(include_outlook=true)`, retry once on `busy`, report counts only. The same text is the recommended scheduled-task prompt.

## 5. Failure and Fallback

- RPC failure → localized error banner; the panel keeps its last good status.
- Missing database → `db:false` with zero counts; the file is not created.
- Provider unresolved → the operator may fill direct Base URL + API Key; `configure_llm` still requires model.
- `startSession` without a workspace → host notice; the panel surfaces the thrown/notified failure.
- LLM disabled → rule pipeline and local BGE remain fully functional.
