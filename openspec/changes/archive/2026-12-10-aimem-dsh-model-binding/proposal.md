# Proposal: 记忆消化改用 DSH 当前模型（不再单独配置 LLM）

## Why

左侧「本地记忆」面板里还有一组独立的模型配置（provider / 模型 / Base URL / API Key），用户要维护第二份模型设置：换 DSH 模型后要回来改，密钥还要在 aimem 配置里存一份。用户要求：**这个 LLM 跟 DSH 的模型关联，不要额外配置**。

更深一层的问题是，独立配置在当前默认 provider 上根本走不通：DSH 默认模型是 `deepseek-account`（OAuth 账号态，请求带 `x-dsh-auth-token` 头和版本/配额门控，且有动态模型目录），Python 端的 OpenAI 兼容直连无法复刻这套鉴权。只有把模型调用交给宿主（`ctx.llm`）才能既跟随 DSH 模型，又不需要任何额外凭据。

## What Changes

1. 面板「LLM 消化」区去掉 provider / 模型 / Base URL / API Key 输入，改成只读一行「跟随 DSH 当前模型：`provider / model`」，保留启用开关、来源白名单、自动晋级阈值。
2. 宿主新增本地回环模型桥（`aimem-llm-bridge.js`）：Python 侧所有 `llm.chat` 调用经 127.0.0.1 + 随机 token 转给宿主的 `ctx.llm`，由 DSH 完成路由、鉴权、重试、配额处理。模型身份每次调用实时读 `agentDefaultModel.currentSelection()`。
3. `aimem/admin` 的 `saveLlm` 只接受 `enabled` / `allowed_sources` / `threshold`；`provider`/`model`/`base_url`/`api_key` 一律 `invalid_request`。
4. `config.json` 不再保存 `llm.provider/model/base_url/api_key`；保存时清除这些历史字段。
5. MCP `configure_llm` 改为只开关消化与来源白名单（无 provider/model 参数）；`sync_now` 去掉 `provider`/`model` 单次覆盖参数。
6. 模型桥不可用（老宿主或 `ctx.llm` 缺失）时，消化按既有 LLMError 降级：规则与本地向量照常，报告里 `llm.status=disabled`，不伪造结论。

## Impact

- 影响规格：`dsh-plugin`（新增 Model Binding，替换原 LLM 配置要求，更新 Guided LLM Tool）。
- 影响代码：`dsh-plugin/index.js`、`aimem-admin.js`、`client.cjs`、`plugin_runtime.py`、`src/aimem/llm.py`、`llm_extract.py`、`kg_extract.py`、`scheduler.py`、`config.py`。
- 兼容性：`llm` 配置块的历史字段被忽略并清除；`configure_llm`/`sync_now` 的 MCP 参数减少（旧调用带多余参数会被忽略或拒绝，见任务）。
- 不涉及：向量嵌入（仍为本地 BGE）、Outlook 授权边界、来源授权语义。

## Success Criteria

- 面板不出现任何模型/密钥输入，只显示 DSH 当前模型。
- 切换 DSH 模型后，下一次消化使用新模型，无需改 aimem 任何配置。
- aimem 的 `config.json` 与 status 响应中都不再出现 provider/model/base_url/api_key 之类的模型配置或密钥。
- 规则管道与既有测试不受影响；`openspec validate --all --strict` 通过。
