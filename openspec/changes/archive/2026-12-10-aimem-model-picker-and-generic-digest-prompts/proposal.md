# Proposal: 消化模型可在 DSH 模型目录里选，初始化/增量提示词改成通用方案

## Why

1. 上一版把消化模型做成「完全跟随 DSH 当前模型」：面板只有一行只读文字，`configure_llm` 也不接受模型。用户的实际判断是「这个无法判断，也不灵活」——想换消化模型就得改 DSH 全局默认，连带影响所有会话；面板也说不清 aimem 到底会用哪个模型。
2. 用户的真实诉求：**模型可以配**，但模型清单直接来自 DSH 已经配置好的 provider，不要再填 Base URL / API Key。
3. 「初始化消化 / 增量消化」两个一键入口的提示词是给某个具体客户项目写的：写死「CAC 首次上线 2025-12-18」、写死「2026-01-01」、写死每天 09:00、还有 `$python -I -S -B $pluginRuntime outlook select` 这种本地并不存在的命令，以及 A/B/C 选项式问答。换个人、换个项目就完全不适用，读起来也很怪。

## Threat Model

T1（单用户、本机可信环境、单 owner）。模型目录只从宿主 `ctx.llm` 只读获取，不新增对外网络入口；桥仍只监听回环并要求 per-process bearer token，pin 只是路由名，不含任何凭据。

## What Changes

1. 面板「LLM 消化」区改成模型下拉：选项来自 DSH 的 `ctx.llm.listProviders()` + `listModels(provider)`，首项「跟随 DSH 当前模型」；保存写可选的 `llm.provider` + `llm.model` pin，选「跟随」则清除。
2. 宿主新增只读 `aimem/admin` 动作 `models`（60 s 缓存、5 s 单 provider 超时、单 provider 失败降级），不启动 Python、不写配置。
3. 桥 `POST /chat` 接受可选 `model:{provider, model}`，格式非法回 `invalid_model` 而不是静默回落；`GET /models` 供 MCP `list_models`。
4. MCP：`configure_llm(model="provider/model" | "dsh")`；新增只读 `list_models`。
5. 「初始化消化」「增量消化」提示词改成通用版本：删掉客户名、写死日期/时间、假命令和 A/B/C 选项。
6. 版本：插件 `0.1.25`，便携包 `1.0.5`。

## In Scope

- 面板「LLM 消化」区改成模型下拉，选项来自 DSH 的 `ctx.llm.listProviders()` + `listModels(provider)`（也就是 DSH 设置里那套 provider/model 目录），首项是「跟随 DSH 当前模型」。
- 保存写 `llm.provider` + `llm.model`；选「跟随」时删除这两个键。
- 宿主新增只读 `aimem/admin` 动作 `models`：返回 provider 列表、每个 provider 的模型、DSH 当前选择；短 TTL 缓存，单个 provider 目录失败只降级该项。
- 桥 `POST /chat` 接受可选 `model:{provider, model}` 覆盖；`GET /models` 供 MCP 读取目录；未指定 override 时仍实时读 `agentDefaultModel.currentSelection()`。
- MCP：`configure_llm(model="provider/model" | "dsh")`；新增只读 `list_models`。
- 「初始化消化」「增量消化」两个提示词改成与项目无关的通用版本：没有客户名、没有写死日期/时间、没有写死路径和假命令，问题用自然语言，执行步骤只依赖当前已有的 MCP 工具。

## Out of Scope

- 不修改 DSH 的模型目录、鉴权、配额或重试策略；不代理任意 URL 的模型调用。
- 不做 per-task 的并发模型隔离（沿用「按响应记账」：证据标签记录实际模型）。
- 不新增运行时依赖、不新增常驻服务、不改 Outlook 授权边界、不改本地 BGE 向量模型。
- 不重做「初始化/增量」两个入口的交互形态（仍是填入新对话草稿，不自动发送）。

## Impact

- 规格：`dsh-plugin` —— MODIFIED `DSH Model Binding`、`Owner-Only Digest Preferences`、`One-Click Digest Entries`；REMOVED `Guided LLM Tool`，ADDED `Guided LLM Tools`。
- 代码：`dsh-plugin/aimem-llm-bridge.js`、`aimem-admin.js`、`index.js`、`client.cjs`、`plugin_runtime.py`、`src/aimem/llm.py`、`src/aimem/config.py` 默认值、相关测试与打包清单。
- 兼容：旧 `config.json` 里若还留着更早的直连 `llm.provider/model`，会被当成 pin 使用；status 报 `source=configured`，面板可一键改回「跟随 DSH」。
- 版本：插件 `0.1.25`，便携包 `1.0.5`。

## Success Criteria

- 面板下拉列出 DSH 里真实存在的 provider 与模型；选「跟随 DSH 当前模型」时不写 pin，行为与上一版一致。
- 选定具体模型后，`sync_now` 的模型调用走该 route（桥收到 pin），证据标签和去重哈希反映该模型；换 pin 就是新批次，旧批次保留。
- 只接受结构化 `model:{provider, model}` 或 `null`；顶层 `provider/model/base_url/api_key` 仍是 `invalid_request`。
- 两个提示词不含客户名、写死日期、写死时间、本机绝对路径或假命令，在任意项目里都能直接执行。
- `openspec validate --all --strict` 通过。
