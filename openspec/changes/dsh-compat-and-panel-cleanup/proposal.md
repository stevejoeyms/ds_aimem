# Proposal: DSH 0.3 Packaging Compatibility & Memory Panel Cleanup

Threat Model: T1 single-user local trusted work environment (personal machine, single owner).

## Why
1. **DSH 0.3 runtime compatibility (`dsh_package` Windows E2E P1-3 / P1-4)**: DSH 0.3.0-rc.1 fetches `<pkg>/client.js` as a classic script, requires `exports["./client"] == "./client.js"`, and needs an `engines.dsh` range compatible with both `0.2.2-rc.5` and `0.3.0-rc.1`. Upstream `ds_aimem` currently only ships `client.cjs` with `exports["./client"] = "./client.cjs"` and lacks `engines.dsh`.
2. **Plugin install description & panel UX**: The plugin install description mentions internal mechanics (`BGE`, `知识图谱`, `Outlook`, `Harness`) instead of telling users how to use it. In the `本地记忆` panel, `LLM 消化` exposes per-source outbound checkboxes (`允许将 DSH 会话发送给消化模型`, `允许将 claude_code 会话发送给消化模型`) whose effect on history vs. new conversations is unclear and redundant with `设置记忆`. Users need a read-only view of their configured scope in `记忆范围与同步`, while keeping `LLM 消化` focused solely on enablement and model selection without mutating `allowed_sources`.

## In-Scope
- Ship `dsh-plugin/client.js` (byte-identical to `client.cjs`), update `package.json` `exports`, `files`, `engines.dsh`, and `build_release.py`, and bump plugin/core version to `0.1.30`.
- Simplify `package.json` `description` and `locale/{zh,en}.json` `meta.description` to usage-focused copy.
- Remove per-source outbound checkboxes from `LLM 消化` in `client.cjs` (`client.js`), place `启用 LLM 消化` above `消化模型`, and keep `saveLlm` limited to `{ enabled, model }` so existing `allowed_sources` (including `[]`) is never silently expanded or cleared.
- Expose `summary_since` and selected Outlook scope in `admin_status()`, and render a read-only「当前记忆范围」summary in `记忆范围与同步`.

## Out-of-Scope
- Changing backend `extraction_policy.py` hard-deny rules or `configure_llm` MCP tool contracts.
- Re-designing per-source retroactive re-digestion semantics.
- Packaging Windows `DSH-Portable-*.zip` (owned by `dsh_package`).
