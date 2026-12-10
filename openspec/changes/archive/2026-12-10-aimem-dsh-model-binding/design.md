# Design: 模型调用交给宿主，aimem 只保留消化偏好

## Context

- 现有链路：`plugin_runtime.py` → `aimem.llm.chat()` → OpenAI 兼容 `/chat/completions`，凭据来自 env（`AIMEM_LLM_*`）或 `config.json` 的 `llm` 块，或从 `~/.dsh` 的 provider 文本块里解析 baseURL + `apiKeyEnv`。
- 该链路的问题：
  1. 用户在面板里维护第二份模型配置；
  2. 默认 provider `deepseek-account` 是 OAuth 账号态：`x-dsh-auth-token` 头、动态模型目录、`ACCOUNT_QUOTA_EXCEEDED` 等失败码、版本门控——Python 端无法等价复刻；
  3. 从 `cordis.patch.yml` 文本里扫 provider 块是脆弱的私有约定（沙箱化配置写进数据库或 `!!js` 表达式时直接失效）。

## Decisions

### D1：模型调用上移到宿主，经 `ctx.llm`（而不是继续猜凭据）

宿主插件与 DSH 同进程，可直接用公开服务：

- `ctx.agentDefaultModel.currentSelection()` → `{provider, model, reasoningEffort?}`，实时反映「设置 → 模型」的当前选择；
- `ctx.llm.prepareCall({provider, model, maxTokens})` + `BlockAssembler` → 一次对话补全，路由/鉴权/重试/配额全部由 DSH 的 adapter 负责。

结论：aimem 不再接触任何模型凭据，也不可能与 DSH 模型选择不一致。

### D2：桥接是本地回环 HTTP + 每次启动随机 token

Python 侧有 6 处调用点（事实抽取、KG 抽取、查询扩展、矛盾初筛、摘要），全部经 `llm.chat()`。为不改这些调用点，保留 `chat()` 作为唯一出口，只把传输换成桥：

- 宿主在 `apply()` 里 `http.createServer` 绑定 `127.0.0.1:0`（随机端口），`crypto.randomBytes(32)` 生成本次启动的 token；
- 端口与 token 只经 `launchOptions().env`（`AIMEM_LLM_BRIDGE_URL` / `AIMEM_LLM_BRIDGE_TOKEN`）注入子进程，不写磁盘、不进 status、不进会话；
- 服务端校验：仅接受回环来源、`Authorization: Bearer <token>`、`POST /chat`、body ≤ 4 MB、请求超时、并发上限（与 `llm.concurrency` 对齐），失败返回 `{ok:false,error}` 而不抛栈；
- 选择 HTTP 而非 stdio 多路复用：MCP 的 stdio 已被协议占用，另起管道要改 `dsh-mcp-client`，回环 + bearer 是成本最低且可审计的方案。

### D3：模型身份以响应为准，用于证据溯源

桥返回 `{content, model:{provider,model}}`；`llm.model_tag()` 输出 `provider/model`，写入 `llm_extract_state.model`、`source_type="llm:<tag>"`、`extractor_version`。去重哈希随之改变，历史批次不会被误判为「同模型已抽过」。

### D4：配置面收缩，历史字段清除

- `Config.llm` 默认值去掉 `provider/model/base_url/api_key`（保留 `enabled/timeout_s/max_batch_chars/allowed_sources/concurrency/extract/extract_kg`）；
- `admin_set_llm` 只写 `enabled/allowed_sources` 与 `auto_promote_threshold`，并在同一次原子写里 `pop` 掉历史模型字段；
- `enabled` 不再要求「先填模型」：模型始终存在（DSH 选择），桥是否可用由 status 的 `llm.bridge` 报告。

### D5：降级路径不变

桥不可用 → `llm.chat` 抛 `LLMError`（`bridge_unavailable` / `no_model_selected` / `model_call_failed`），调用方（`sync`、`_run_llm_pool`、`triage_conflicts`、查询扩展）已有的降级逻辑照旧：规则管道、本地向量、图谱规则关系不受影响，报告写 `llm.status=disabled` 与 `error`。

### D6：非 DSH 环境仍可直连（保留但不暴露）

`AIMEM_LLM_BASE_URL/API_KEY/MODEL` 环境变量与 `llm.provider` 的 DSH 注册表解析保留为 CLI/测试逃生口；插件路径永不写它们，面板也不显示。桥存在时优先级最高。

## Risks / Trade-offs

- **回环端口暴露**：仅 bearer token 可调用，token 32 字节随机、随进程生命周期；服务只做「发消息给模型」，不接受任意 URL 或文件路径，能力等价于宿主自身。
- **每次调用实时读模型**：消化进行中切换模型会让同一批任务混用两个模型；标签按每次响应记录，可追溯，不做额外锁定（用户可能就是想换）。
- **进程重启**：桥端口/token 变化时，MCP 子进程随插件重启而重启，env 同步刷新；不写磁盘意味着没有陈旧描述文件问题。

## Migration

1. 升级后首次 `saveLlm` 或首次 status 读取时，面板显示 DSH 模型；历史 `llm.provider/model/base_url/api_key` 在下一次保存时被删除。
2. 升级后 `enabled` 保持不变；若之前因「未填模型」而无法启用，现在可以直接启用。
3. `configure_llm` 的 provider/model 参数取消：工具 schema 不再声明这两个参数，仍按旧签名调用的客户端会收到参数校验错误，面板下发的提示词已同步改写。

## Verification

- Node：桥单测（鉴权、非回环拒绝、body 上限、模型选择透传、`ctx.llm` 缺失降级）+ 既有 client/admin 测试改造。
- Python：`llm.chat` 桥分派、`model_tag`、`admin_set_llm` 只接受三字段并清除历史字段、`configure_llm` 新签名。
- 端到端：`openspec validate --all --strict`；插件打包后跑 `index.test.mjs` 与打包树 admin runner 测试。
