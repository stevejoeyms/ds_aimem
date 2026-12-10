# Tasks: 记忆消化改用 DSH 当前模型

## 1. 规格与计划

- [x] 1.1 写 proposal / design / spec delta / tasks（本目录）
- [x] 1.2 `openspec validate aimem-dsh-model-binding --strict` 通过

## 2. 宿主：模型桥

- [x] 2.1 新增 `dsh-plugin/aimem-llm-bridge.js`：回环 HTTP 服务，bearer token、仅 `POST /chat`、body 上限、请求超时、并发上限
- [x] 2.2 路由解析：`ctx.agentDefaultModel.currentSelection()` → `ctx.llm.prepareCall` + `BlockAssembler`，返回 `{content, model:{provider,model}}`
- [x] 2.3 `index.js`：启动桥并把 `AIMEM_LLM_BRIDGE_URL/TOKEN`（含 provider/model 提示）注入 `launchOptions().env`；`ctx.get('llm')`/`ctx.get('agentDefaultModel')` 缺失时按 `no_llm_service`/`no_model_selected` 降级而不报错（软依赖，不因缺服务拖垮插件加载）
- [x] 2.4 桥可关闭（`ctx.on('dispose')`）且幂等

## 3. 宿主：admin RPC 与包文件

- [x] 3.1 `aimem-admin.js`：`saveLlm` payload 白名单改为 `enabled/allowed_sources/threshold`，其余字段 `invalid_request`
- [x] 3.2 `package.json` `files` 加入 `aimem-llm-bridge.js`；`build_release.py` 允许清单同步
- [x] 3.3 `aimem-admin.test.cjs` 更新（模型字段被拒、正常保存）

## 4. 客户端面板

- [x] 4.1 `client.cjs`：删除 provider/模型/Base URL/API Key 输入与 datalist，改为只读「跟随 DSH 当前模型」行（含桥不可用提示）
- [x] 4.2 保存只提交 `{enabled, allowed_sources, threshold}`；移除「启用前必须填模型」校验
- [x] 4.3 初始化提示词去掉 `configure_llm(provider/model)` 写法，改为「模型跟随 DSH 当前选择」
- [x] 4.4 `client.test.cjs` 更新为新面板（渲染、保存参数、空白名单、模型只读展示）

## 5. Python 运行时

- [x] 5.1 `llm.py`：`_bridge()` 读 env；`resolve()` 桥优先；`chat()` 走桥；新增 `model_tag()`；错误码 `bridge_unavailable`/`no_model_selected`/`model_call_failed`
- [x] 5.2 `llm_extract.py` / `kg_extract.py`：`state_hash` 与 tag 用 `llm.model_tag()`，去掉 per-call provider/model 覆盖
- [x] 5.3 `scheduler.py`：`sync()` / `_run_llm_pool()` 去掉 `provider/model` 形参
- [x] 5.4 `config.py`：`llm` 默认值去掉 `provider/model/base_url/api_key`
- [x] 5.5 `plugin_runtime.py`：`admin_status` 的 `llm` 报 `{enabled, allowed_sources, threshold, model:{provider,model,source}, bridge:{available}}`，去掉 `providers` 目录；`admin_set_llm` 只接受三字段并清除历史字段；`configure_llm` 新签名；`sync_now` 去覆盖参数
- [x] 5.6 `test_plugin_runtime.py` 更新 + 新增桥/清理断言

## 6. 验证与收尾

- [x] 6.1 Node 全量测试通过（含条件跳过的打包树用例）
- [x] 6.2 Python 全量测试通过
- [x] 6.3 打包 `local-aimem-memory-0.1.24.tgz` 并在打包树里跑 admin runner / 桥自检
- [x] 6.4 `openspec validate --all --strict`；归档变更并同步主规格
- [x] 6.6 打包树端到端：`e2e_llm_bridge.py`（打包运行时 → 桥 → 台账，模型标签 `deepseek-account/deepseek-flash`，重放 0 次模型调用）
- [x] 6.5 更新 `dsh-plugin/README.md` 与 `src/aimem` 文档里关于独立 LLM 配置的描述