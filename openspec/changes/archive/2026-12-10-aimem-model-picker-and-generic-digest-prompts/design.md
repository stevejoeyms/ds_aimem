# Design: 模型目录来自宿主，pin 随请求下发；提示词与项目解耦

## Context

- 上一版：`aimem-llm-bridge.js` 每个 `POST /chat` 都实时读 `agentDefaultModel.currentSelection()`；`config.json` 只有 `enabled/allowed_sources/threshold`；面板只读展示 `provider / model`。
- 宿主的模型目录是公开服务：`ctx.llm.listProviders()` → `[{id, name}]`，`ctx.llm.listModels(provider)` → `[{provider, id, name, description?, inputModalities?, badge?}]`（adapter 可动态拉取，含账号态模型）。
- 因此「让用户选模型」不需要 aimem 自己维护目录，也不需要凭据：把 DSH 的目录原样列出来即可。

## Decisions

### D1：模型选项目录来自 `ctx.llm`，不落盘

`aimem/admin` 新增只读动作 `models`，在本进程内调用 `listProviders()` + 逐个 `listModels()`，返回：

```json
{ "providers": [{ "id": "...", "name": "...", "models": [{ "id": "...", "name": "...", "badge": {"text": "...", "tone": "..."} }] }],
  "selection": { "provider": "...", "model": "..." } }
```

- 结果缓存 60 s（同一面板多次渲染不重复拉取），并提供 `refresh` 语义：面板的「刷新」按钮重新读 status 时清缓存（`models` 动作带 `refresh:true`）。
- 单个 provider 的 `listModels` 失败/超时（5 s）只把该 provider 标 `error` 并给空模型，其余照常；`ctx.llm` 缺失时返回 `{available:false, reason:"no_llm_service"}`。
- 不校验用户选择是否在目录内：DSH 核心路由本来就接受未列出的 model id，目录只是建议；但格式必须合法（见 D3）。

### D2：pin 存在 aimem 配置，但只存路由名

`config.json` 的 `llm` 增加两个可选键 `provider` / `model`：

- 两个都有 = 固定用这个 route；status 报 `model.source="configured"`。
- 任一缺失 = 跟随 DSH 当前选择；status 报 `model.source="dsh"`，并把 `default:{provider,model,label}` 一起返回，供「跟随 DSH 当前模型（a / b）」这一项显示。
- `base_url` / `api_key` 仍然不允许出现：写入路径会删掉历史键，status 永不返回凭据。

### D3：pin 是每次请求的可选覆盖，桥仍然默认读实时选择

`POST /chat` body 增加可选 `model:{provider, model}`：

- 桥校验格式（provider `^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$`，model `^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,159}$`）；不合法回 `invalid_model`，不降级成默认模型（避免「以为换了模型其实没换」）。
- 有 pin 用 pin；没有则 `describeSelection(ctx)`；两者都没有才 `no_model_selected`。
- 响应始终回 `model:{provider, model}`（实际调用），Python 侧继续用响应记账。

### D4：Python 侧 pin 从配置读，进程级默认只作兜底

- `resolve()` 桥分支：`want > config.llm.provider/model > live（最近一次响应） > env(AIMEM_LLM_PROVIDER/MODEL)`。
- 只有 pin（来自 config 或显式 want）才在 `/chat` body 里带 `model`；跟随模式不带，保证 DSH 中途换模型时下一次调用立即生效。
- `model_tag()` 仍返回 `provider/model`；pin 模式下稳定，跟随模式下取最近一次响应（进程内缓存）。

### D5：MCP 与面板走同一条写入路径

- `configure_llm(enabled, allowed_sources?, auto_promote_threshold?, model?)`：`model` 接受 `"dsh"`（清 pin）或 `"provider/model"`。
- 新增 `list_models()`：经桥 `GET /models` 返回同一份目录（read-only，不触发模型调用）。
- 两个入口都走 `admin_set_llm` 的同一套校验，不出现第二条写配置的路径。

### D6：提示词与项目解耦

- 初始化：先读状态 → 用自然语言问三件事（来源、Outlook 回填起点、要不要每日任务）→ 按回答执行 `configure_sources` / `configure_llm` / `sync_now` / `schedule_create`。
- 增量：直接 `sync_now(include_outlook=true)`，`busy` 重试一次，只报统计，不改任何配置/任务。
- 删除：客户名与上线日期、写死的回填日期、写死的 09:00、`$python ... outlook select` 假命令、A/B/C 选项编号。
- 保留：回填起点只能本机命令行设置、每个文件夹每次推进一天这两条真实约束（用自然语言说明，不贴伪命令）。

## Risks / Trade-offs

- **目录拉取可能慢**：账号态 provider 的 `listModels` 可能走网络；因此独立动作 + 60 s 缓存 + 5 s 超时 + 单 provider 降级，面板首次打开不为目录阻塞。
- **pin 指向不存在的模型**：调用时由 DSH 返回错误码，aimem 按既有降级路径报 `llm.status=disabled`，不伪造结论；面板把未知 pin 显示为「不在当前列表」。
- **旧配置被当成 pin**：升级前遗留的 `llm.provider/model` 会被当成 pin；status 的 `source` 会暴露这一点，面板首项仍是「跟随 DSH」，保存即清除。
- **跟随模式下的标签时效**：进程启动时的 env 默认值可能过期；因此跟随模式标签取最近一次响应的实际模型，只有进程内第一次调用之前会用 env 默认值（旧行为，未变差）。

## Migration

1. 升级后 status 新增 `llm.default` 与 `llm.model.source`，旧字段全部保留；面板多一个下拉和「刷新模型列表」。
2. 若 `config.json` 有旧 `llm.provider/model`：面板显示为已选中的 pin，用户可切回「跟随 DSH 当前模型」并保存，两个键即被删除。
3. MCP `configure_llm` 多一个可选参数，旧调用不受影响；新增 `list_models` 不影响现有工具。

## Verification

- Node：桥（pin 覆盖、非法 pin、`/models` 目录、单 provider 失败降级、缓存）、admin（`models` 动作只读、`saveLlm` 接受/拒绝 pin）、client（下拉选项、保存 payload、跟随模式不写 pin、通用提示词断言）。
- Python：`resolve` pin 优先级、`/chat` body 只在 pin 时带 model、`model_tag`、`_digest_prefs` 两种 source、`admin_set_llm` 的 model 校验、`list_models` 桥读取。
- 端到端：打包树 `e2e_llm_bridge.py`（pin 一次 + 跟随一次）；
- `openspec validate --all --strict`。
