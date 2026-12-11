# Proposal: 模型抽出的事实由 sync 收尾晋级，面板去掉自动晋级阈值

## Why

1. 面板上的「自动晋级阈值」是给规则候选用的，但它只在写入那一刻决定状态；真正做晋级的 `digest()` 在 DSH 插件路径里从不运行（`_sync_and_record` 只调 `sync()`）。把它调高不会变成「待人审」，只会让规则事实永远停在候选；DSH 也没有审核界面。
2. 更严重的是模型抽出的事实：`llm_extract` 一律写 `candidate`，README 说「`digest` 时 ≥0.9 自动晋级」，但插件不跑 `digest`，所以这些事实永远不会变成 `active`，也不会出现在 `recall` 里。实测用真模型抽出 3 条候选后，面板的「结论记忆」不会增加。
3. 用户已经明确：这个阈值参数没必要，默认是多少就按默认来。查证默认一直是 0（0.1.23/0.1.24/0.1.25 相同）。

## Threat Model

T1（单用户、本机可信环境、单 owner）。晋级只在本地 SQLite 内改状态，不新增对外入口；模型置信度来自模型自报，但引句已在 `llm_extract.ingest` 做原文锚定，晋级不放松这条校验。

## What Changes

1. 核心 `sync()` 收尾新增一次幂等晋级：`source_type LIKE 'llm:%'` 且 `confidence >= 0.9` 的 `candidate` → `active`；每次 sync 都跑，历史卡住的候选也会被补上。
2. 面板删除「自动晋级阈值」输入框；`saveLlm` 只提交 `{enabled, allowed_sources, model}`，不再写 `auto_promote_threshold`。
3. `aimem/admin` 的 `saveLlm` 白名单去掉 `threshold`；`admin_set_llm` 不再解析/写入该键；status 的 `llm` 不再返回 `threshold`。
4. MCP `configure_llm` 去掉 `auto_promote_threshold` 参数，只保留 `enabled` / `allowed_sources` / `model`。
5. `config.json` 的 `auto_promote_threshold` 字段保留（默认 0），只作为核心/CLI 的配置文件项；面板与 MCP 不再暴露。
6. README / STATUS / ARCHITECTURE / PITFALLS 同步改成「sync 收尾晋级」，不再写「digest 时晋级」或「面板可调阈值」。
7. 版本：插件 `0.1.26`。

## In Scope

- `scheduler.py`：新增 `LLM_AUTO_PROMOTE = 0.9` 与 `promote_llm_candidates(conn)`，在 `sync()` 的 LLM 池之后调用；`digest()` 的内联 SQL 复用同一常量。
- `client.cjs`：删阈值输入、表单校验、保存字段；LLM 区补一句「模型事实 ≥0.9 自动生效，其余留在候选」的说明。
- `aimem-admin.js` / `plugin_runtime.py`：收紧保存契约与 status 字段。
- 测试：核心晋级单测、sync 集成、面板 payload、admin 拒绝 threshold、MCP schema。

## Out of Scope

- 不改 `digest()` 对非模型候选「一刀切晋级」的既有语义；CLI 仍可用 `aimem sync --digest`。
- 不新增人工审核界面；低置信模型候选仍留在 `candidate`。
- 不改模型路由、桥协议、Outlook 边界、向量模型。
- 不重建便携包（本次只出插件 `0.1.26`；1.0.5 便携包里仍是 0.1.25）。

## Impact

- 规格：`dsh-plugin` —— MODIFIED `Owner-Only Digest Preferences`、`Guided LLM Tools`；ADDED `Model Fact Promotion on Sync`。
- 兼容：旧 `config.json` 里的 `auto_promote_threshold` 不会被删除，也不会被面板覆盖；旧面板若仍发送该键会被 `invalid_request` 拒绝（客户端与服务端同包升级）。
- 版本：插件 `0.1.26`。

## Success Criteria

- 真模型抽出 confidence 0.95 / 0.5 两条事实，跑一次 `sync_now` 后：0.95 变成 `active` 并出现在 `recall`，0.5 仍是 `candidate`。
- 面板不再出现「自动晋级阈值」；保存后的 `config.json` 没有新增/改写该键。
- `configure_llm` 的 schema 不再含 `auto_promote_threshold`。
- `openspec validate --all --strict` 通过，Node/Python 测试全绿。
