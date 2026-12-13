## MODIFIED Requirements

### Requirement: One-Click Digest Entries
面板 MUST 提供「设置记忆」及次级「立即同步」，保留模型设置。引导预填新对话且不自动发送，不写死客户、路径、日期或命令。

#### Scenario: Initialize opens an interview prompt
- **WHEN** 首次设置或重新编辑
- **THEN** 可多选 DSH（首次默认）、检测到的其他 AI 助手（如 Claude Code、Codex、Kiro）及 Outlook，已有选择予以回显，不主动询问每日任务

#### Scenario: Incremental opens an execution prompt
- **WHEN** 点击立即同步
- **THEN** 预填待确认的同步指令，使用既有增量策略并报告结果，不修改配置或日程，未明确请求时不读邮件

#### Scenario: Prompts carry no project specifics
- **WHEN** 生成任一引导
- **THEN** 不写死项目名、日期、时刻、本机路径或内部命令

#### Scenario: Initialize still states the real constraints
- **WHEN** 选择 Outlook
- **THEN** 只展示可用的本机授权范围与真实回填进度，不承诺一次完成

### Requirement: Owner-Only Digest Preferences
The plugin MUST expose `aimem/admin` to the owner only and patch only the digest preference fields (`enabled`, `allowed_sources`, and an optional `model` pin, and a local-only incremental default on first model setup) without materializing unrelated configuration defaults. The panel MUST NOT send `threshold`; `auto_promote_threshold` remains a file/CLI setting for the core rule pipeline. A pin is limited to provider/model names; endpoints and credentials MUST NOT be part of any aimem configuration.

#### Scenario: Non-owner is rejected
- **WHEN** a non-owner peer calls `aimem/admin`
- **THEN** the gateway rejects the call before the handler (a direct handler call also returns `forbidden`), and no Python process starts.

#### Scenario: Preference save does not authorize sources
- **WHEN** `saveLlm` runs on a home whose `config.json` has no `sources` declaration
- **THEN** the file gains only `llm`, any pre-existing `auto_promote_threshold` is left untouched, and `load_local()` still limits sources to `dsh`.

#### Scenario: Empty allowlist means no outbound
- **WHEN** `saveLlm` stores `allowed_sources: []`
- **THEN** status returns `[]`, the panel renders the DSH checkbox unchecked, and no collected source may be sent to the model.

#### Scenario: Model fields are rejected
- **WHEN** `saveLlm` carries a top-level `provider`, `model`, `base_url`, or `api_key` field, or a `model` pin that is not `null` or `{provider, model}` strings
- **THEN** the host returns `invalid_request` and leaves `config.json` unchanged.

#### Scenario: Legacy model fields are cleared
- **WHEN** an existing `config.json` still holds `llm.base_url` or `llm.api_key` and the owner saves preferences
- **THEN** those keys are removed from the file and the remaining `llm` keys, including a valid pin, are preserved.

#### Scenario: Invalid preference is rejected
- **WHEN** `saveLlm` names an unsupported source, omits `enabled`, or includes a `threshold` key
- **THEN** the host rejects the request with `invalid_request` and leaves `config.json` unchanged.

#### Scenario: Model listing is owner-only and side-effect free
- **WHEN** the owner calls `aimem/admin` with `action: "models"`
- **THEN** the host returns the catalog without starting a Python process, running a sync, or writing configuration.

### Requirement: Guided LLM Tools
The MCP server MUST expose `configure_llm` to enable or disable digestion, constrain which sources may be sent, and optionally pin the digest model to one `provider/model` route from the DSH catalog or clear the pin back to the DSH selection; it MUST expose `list_models` as a read-only catalog query. Neither tool may accept an endpoint, credential, or promotion threshold.

#### Scenario: Guided flow pins a model
- **WHEN** the owner separately requests a model change outside onboarding and calls `configure_llm(enabled=true, allowed_sources=["dsh"], model="deepseek-account/deepseek-flash")`
- **THEN** the validated write path stores `llm.provider` and `llm.model`, and status reports `model.source="configured"` with that route.

#### Scenario: Guided flow clears the pin
- **WHEN** `configure_llm(model="dsh")` runs
- **THEN** `llm.provider` and `llm.model` are removed and status reports `model.source="dsh"` with the harness selection.

#### Scenario: Catalog listing is read-only
- **WHEN** `list_models` is called
- **THEN** it returns the providers and models advertised by the harness catalog without starting a model call, writing configuration, or requiring an endpoint or key.

#### Scenario: Tool arguments carry no credential
- **WHEN** the tool descriptions and schemas are read
- **THEN** they expose no base URL or API key parameter and state that the model list comes from the DSH configuration.

#### Scenario: Promotion threshold is not a tool argument
- **WHEN** `configure_llm` is called with `auto_promote_threshold` or any unknown argument
- **THEN** the harness schema exposes no such parameter, the extra value is dropped before the tool runs, and no `auto_promote_threshold` is written; promotion stays fixed at the sync boundary.

## ADDED Requirements

### Requirement: Independent summary choices
引导 MUST 分别问「本次是否用 AI 总结历史对话？」和「今后新增对话是否自动用 AI 总结？」，说明历史用量及本地处理方式，不修改模型、启用状态或外发授权。

#### Scenario: 仅总结新增
- **WHEN** 选择历史不用、增量使用，且已手动配置并授权
- **THEN** 历史只做本地处理，只有新增的授权对话内容可以提交总结

#### Scenario: 仅总结历史
- **WHEN** 选择历史使用、增量不用且授权有效
- **THEN** 本次总结后，后续手动及被动同步只做本地处理

#### Scenario: 模型未就绪或未授权
- **WHEN** 用户选择 AI 总结但缺少必要配置或授权
- **THEN** 提示前往设置，默认仅本地处理，不自动开通或补发

### Requirement: Outlook scope and exclusions
引导 MUST 仅在选择邮件后询问已授权文件夹、时间范围及可修改的排除内容，实际采集遵守确认范围。

#### Scenario: 筛选流程通知
- **WHEN** 用户确认默认排除项
- **THEN** 排除验证码、营销、系统提醒、Jira 和 Confluence 自动流程及订阅通知、审批提醒和自动定期报表，保留含人工讨论或决策的邮件，支持调整及自定义发件人、关键词

#### Scenario: 时间或筛选无法应用
- **WHEN** 近三个月、近一年、全部历史或自定义范围及排除项无法按确认值应用
- **THEN** 跳过邮件并说明原因，不扩大采集范围
