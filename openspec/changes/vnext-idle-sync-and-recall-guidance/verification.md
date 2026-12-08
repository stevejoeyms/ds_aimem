# Verification & E2E Acceptance Spec (OpenSpec Stage 1 + Stage 2)

**Threat Model:** T1 单人本机受信任工作环境（Windows x64 + DSH Desktop + Harness Python 3.12）
**Impact Categories:** `recovery-concurrency`, `local-runtime`

---

## 1. Stage 1：跨平台确定性门禁（已通过）

| 检查项 | 命令 | 结果 |
| --- | --- | --- |
| DSH Plugin 单测 | `python3 -B -m unittest discover -s dsh-plugin -p "test_*.py" -v` | 17 tests OK |
| Memory Core 单测 | `PYTHONPATH=src python3 -B -m unittest aimem.tests.test_ledger aimem.tests.test_v11 aimem.tests.test_preferences -v` | 29 tests OK |
| DSH Web/Prompt 测试 | `node --test dsh-plugin/client.test.cjs dsh-plugin/index.test.mjs` | 5 passed, 0 failed |
| OpenSpec 校验 | `openspec validate vnext-idle-sync-and-recall-guidance --strict` | valid |

---

## 2. Stage 2：Windows x64 / DSH Desktop 实机 E2E 必测场景（待执行）

请在 **Windows x64 + DSH Desktop + 真实 `llama-server.exe`（`bge-small-zh-v1.5-q8_0.gguf`）** 下使用独立临时 `AIMEM_HOME` / `DSH_HOME` 执行以下 8 个场景；每个场景均需同时验证**正例结果**与**零副作用/反例拒绝**。

### SC-01：瞬时记忆（`remember`）秒级生效与偏好隔离
- **步骤**：在新会话调用 `remember(content="以后用中文简洁回答，先给结论", kind="preference")`，再调用 `remember(content="Orion 项目采用 PostgreSQL", kind="decision", scope="orion")`。
- **正例断言**：两次调用均秒级返回且不启动 `llama-server.exe`；`prompt-preferences.json` 仅包含 `language` / `verbosity` / `answer_order` 三个枚举指令。
- **零副作用断言**：`Orion` 项目事实/决策**不得**出现在 `prompt-preferences.json` 或新会话系统提示中；新开会话不提及“上次”时询问“Orion 用什么数据库”，模型应主动调用 `recall` 并带出处命中。

### SC-02：`@aimem` 与隐式延续触发 `recall`（含跨项目/降级）
- **步骤**：新开对话输入 `@aimem 我们之前定的数据库是什么`，随后再测一句普通编程问题“Python dict 如何合并”。
- **正例断言**：`@aimem` 触发 `recall`（并命中已入库证据/记忆 + 1–2 跳关联图谱边，带 `source_id` 去重）。
- **反例断言**：普通编程问题不触发无意义 `recall`；当 `bge` 禁用或本地服务不可用时，静默退回 FTS5 且不阻塞回答。

### SC-03：启动被动吸收（24h 冷却 + 失败退避）
- **步骤**：清空/新建测试库启动 MCP 服务（`AIMEM_PASSIVE_SYNC_INTERVAL_HOURS=24`），确认后台非阻塞执行一次 `sync_now(include_outlook=False)`；随后立刻重启 MCP 服务。
- **正例断言**：首次启动自动增量入库并刷新向量索引；回执推进 `last_success_at`。
- **反例断言**：24 小时内第二次启动跳过同步；`include_outlook=False` 下不扫描 Outlook 文件夹。

### SC-04：双信号空闲防抖增量同步（`IdleSyncMonitor`）
- **步骤**：设置 `AIMEM_IDLE_SYNC_SECONDS=5`、`AIMEM_IDLE_SYNC_COOLDOWN_MINUTES=1`。向 `~/.dsh/sessions/.../session.v4.jsonl.zstd` 写入新轮次对话，并在前 3 秒持续更新文件 `mtime` 或调用一次 `status()`；随后静置超过 5 秒。
- **反例断言**：在文件持续写入或 MCP 刚活动期间，空闲同步**不得**抢跑触发。
- **正例断言**：双信号静置满阈值后后台触发一次 `sync_now(include_outlook=False)`，新对话内容与 `remember` 遗留未向量化行完成增量入库与向量化；冷却窗口内不再重复触发；设为 `0` 时完全关闭。

### SC-05：增量去重与无变动零 `llama-server.exe` 拉起
- **步骤**：在所有源文件与 `memory_embedding` 均已同步后，再次执行 `sync_now()`（或等待空闲探测），并监测进程列表。
- **正例断言**：`msg_cursor`、`kg_extract_state` 与 `LEFT JOIN memory_embedding` 均跳过已处理数据；`vector_index_ready == true` 且全程**未启动** `llama-server.exe`。

### SC-06：异常自愈与 `busy` 并发保护
- **步骤**：占用 `sync_lock` 或模拟配置短暂不可读，同时让空闲探测轮询运行；随后释放锁并恢复配置。
- **正例断言**：单轮探测异常/锁竞争只打印异常类型到 `stderr`，`aimem-idle-sync` 线程保持存活并在下一合法窗口恢复同步。

### SC-07：优雅退出与零孤儿进程（`llama-server.exe`）
- **步骤**：在 `local_embedding` 正在拉起或执行向量化期间关闭 MCP stdin（模拟 DSH 退出/重启），等待进程退出后检查任务管理器/进程表。
- **正例断言**：`main()` 在 `finally` 中依次执行 `monitor.stop()`、`join_passive_sync()` 与 `terminate_active_children()`（`_SHUTTING_DOWN=True` 阻止并发新拉起）；退出后系统中**零残留**本次会话创建的 `llama-server.exe`。

### SC-08：既有 Windows Release / Outlook E2E 回归
- **步骤**：运行仓库既有 Windows 实机门禁 `dsh-plugin/e2e_release.py` 与 `dsh-plugin/e2e_model_extraction.py`。
- **正例断言**：全部用例通过，且 Outlook 仍严格遵守点名目录授权与 `untrusted_source=True` 边界。

---

## 3. 归档前/后 OpenSpec 门禁
1. Stage 2 全部通过后，将实跑报告摘要补入本文件并勾选 `tasks.md` Stage 2。
2. 按依赖顺序归档：
   - `openspec archive vnext-chat-memory-sync`
   - `openspec archive vnext-idle-sync-and-recall-guidance`
3. 归档后执行：`openspec validate --all --strict`。
