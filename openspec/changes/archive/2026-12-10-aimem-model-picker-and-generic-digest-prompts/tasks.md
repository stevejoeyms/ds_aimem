# Tasks: 模型目录选择与通用提示词

## 1. 规格与计划

- [x] 1.1 写 proposal / design / spec delta / tasks（本目录）
- [x] 1.2 `openspec validate aimem-model-picker-and-generic-digest-prompts --strict` 通过

## 2. 宿主：目录与 pin

- [x] 2.1 `aimem-llm-bridge.js`：`createModelCatalog(ctx)`（60 s 缓存、5 s 单 provider 超时、单 provider 失败降级、`refresh` 清缓存），`GET /models`
- [x] 2.2 `aimem-llm-bridge.js`：`POST /chat` 接受可选 `model:{provider,model}`，格式校验失败回 `invalid_model`，响应回实际 route
- [x] 2.3 `aimem-admin.js`：新增只读 `models` 动作（不进 busy 闸门、不启动 Python），`saveLlm` 接受 `model` pin
- [x] 2.4 `index.js`：创建目录读取器注入 admin；`files` / `build_release.py` 清单无需新增文件

## 3. 运行时 Python

- [x] 3.1 `src/aimem/llm.py`：`resolve()` 桥分支采用 pin 优先级（want > config > live > env）；仅 pin 时 `/chat` 带 `model`；新增 `bridge_models()`；`model_tag()` 跟随模式下取最近响应
- [x] 3.2 `plugin_runtime.py`：`_digest_prefs` 报 `model.source` 与 `default`；`admin_set_llm` 校验/写入 `model` pin；`configure_llm(model=...)`；新增 `list_models`
- [x] 3.3 `src/aimem/config.py` 默认值不写 pin（缺失即跟随），docstring 同步

## 4. 客户端面板

- [x] 4.1 `client.cjs`：模型下拉（跟随 + 目录分组 + 未知 pin 兜底）+ 刷新模型列表；保存 payload `{enabled, allowed_sources, threshold, model}`
- [x] 4.2 `client.cjs`：通用化「初始化消化」「增量消化」提示词，删除客户名/写死日期/时间/路径/假命令
- [x] 4.3 面板不再出现任何 Base URL / API Key / free-text 模型输入

## 5. 对抗性测试（3–8 条）

- [x] 5.1 桥：`model` 带控制字符/超长/provider 为空 → `invalid_model`，一次模型调用都不发生
- [x] 5.2 桥：一个 provider 的 `listModels` 抛错、另一个正常 → 目录仍返回两个 provider，坏的标 `error`
- [x] 5.3 桥：`/models` 无 token / 非回环 → 401/403，且不触发 `listModels`
- [x] 5.4 admin：`models` 动作带多余字段、非 owner、payload 超过 8 KB → `invalid_request`/`forbidden`
- [x] 5.5 admin：`saveLlm` 的 `model` 为 `{provider:"", model:"x"}`、`{provider:"p"}`、字符串、数组 → `invalid_request`
- [x] 5.6 Python：pin 时 `/chat` body 带 model；跟随时不带（模拟 DSH 中途换模型）
- [x] 5.7 客户端：跟随模式保存不写 `model`；显式选择写 `{provider, model}`；两个提示词不含 `CAC`/年份/09:00/`$python`
- [x] 5.8 打包树：`e2e_llm_bridge.py` 跑一次 pin、一次跟随，证据标签分别正确

## 6. 跨平台核心闸门（Windows 无关）

- [x] 6.1 `python -m unittest`：`src/aimem/tests` 208 项通过（3 跳过）
- [x] 6.2 纯规则管道回归：`test_plugin_runtime.py` 33 项通过（含无桥场景 `enabled` + 降级）

## 7. Windows / DSH / 本地 BGE 闸门

- [x] 7.1 Node：`client.test.cjs` 9 + `aimem-admin.test.cjs` 5(+1 跳过) + `aimem-llm-bridge.test.cjs` 11 + `index.test.mjs` = 26 通过
- [x] 7.2 打包树 admin runner：6/6（status / saveLlm pin / 清除 / models 动作）
- [x] 7.3 打包树 `e2e_llm_bridge.py`：`{"bridge_calls":4,"pinned_calls":2,"model_tags":["llm:deepseek-account/deepseek-flash","llm:zai-coding-cn/glm-5.3"],"replay_calls":0}`
- [x] 7.4 打包 `local-aimem-memory-0.1.25.tgz`（79,821,002 字节，SHA-256 `486b7657…`），便携包 `DSH-Portable-1.0.5-win-x64.zip`（546,090,702 字节，8,913 文件，SHA-256 `39A5538C…`）

## 8. 收尾

- [x] 8.1 更新 `dsh-plugin/README.md`、`dsh_package` 文档与发布说明（RELEASE-1.0.5 / TEST-REPORT / PLAYBOOK §14 / PLUGIN-ISSUES / BUILD）
- [x] 8.2 `openspec validate --all --strict`（6/6）通过；已归档为 `2026-12-10-aimem-model-picker-and-generic-digest-prompts`，主规格 +1 ~3 -1
- [x] 8.3 两个仓库提交（本地，不推送）：`ds_aimem` 代码与归档、`dsh_package` 文档与发布说明
