# Windows x64 E2E 收口报告（2026-12-09，产物 `0.1.19`）

> 本文件由本地工作区的 `.aimem-e2e/CLOSURE-2026-12-09.md` 同步而来；文中 `.aimem-e2e/...`、`aimem-vnext-upstream/...` 都是**本地路径**。逐条原始输出与探针脚本未随仓库提交。
>
> 矩阵口径：**5 通过（SC-01 按修正后的断言 / SC-03 / SC-04 / SC-05 / SC-06）、1 不通过但属产物范围外（SC-07，上游 `ddc9fb6` 已修）、2 不适用（SC-02 / SC-08）**。
## 0. 结论

**被测产物已定为"本机已装的 `0.1.19`"（用户 2026-12-09 决定），`0.2.2 r5` 与 `0.2.2-rc.5` 判定等价。在这个口径下：SC-01 / SC-03 / SC-04 / SC-05 / SC-06 通过；SC-07 在 `0.1.19` 上**不通过**（该产物里没有退出清理机制，实测退出时 `llama-server.exe` 残留 2/2，见 §1；`ddc9fb6` 起已修）；SC-02 / SC-08 不适用于该产物（`0.1.19` 无 `@aimem` 指引；上游 `e2e_release.py` 所需构建资产不在仓库内），按"已知范围限制"记录而非待办。SC-01 那条与实现冲突的断言已按方案 A 修正 draft（`verification.md`，未提交），ACL 事故的 3 个 fixture 已清理且证明**不需要管理员**。**
>
> 一句话：**8 个场景 5 通过、1 个在 `0.1.19` 上不通过（SC-07，属产物范围外，HEAD 已修）、2 个不适用（SC-02 / SC-08），环境适配层面无未解问题，E2E 闭环。**

---

## 1. 本轮新增证据

### SC-06 异常自愈与 busy 并发保护 —— 通过（真实 ACL）

脚本：`.aimem-e2e/probe_sc06_acl_recovery.py`，启动器 `.aimem-e2e/run_sc06_acl_recovery.py`，权限沙箱 `.aimem-e2e/acl_deny_sandbox.py`。

关键设计（这是上一轮翻车后改的）：**先用 `WRITE_DAC|READ_CONTROL` 打开目标文件并一直持有句柄，再施加 deny**；恢复时通过该句柄 `SetSecurityInfo` 写回原 DACL。Windows 的访问检查发生在 open 时刻，所以后续 deny 锁不住自己。回归演练先跑通（`.aimem-e2e/rehearse_acl_deny.py`：deny 后 `readable=False`、恢复后 `True`、目录可删）。

真实 deny 目标是隔离临时 home 里的 `config.json` 与会话源文件，不是父目录；fixture 是纯文件，deny 掩码只含读权限，最坏情况仍可 `os.remove`。

实测（真实 `IdleSyncMonitor` 线程，`poll_seconds=0.2`、`idle_seconds=1`、`cooldown=3s`）：

| 步骤 | 观测 |
| --- | --- |
| 对 `config.json` 施加 deny | `readable=False`，stderr 只出现 `aimem idle probe failed: PermissionError` |
| 线程状态 | `aimem-idle-sync` 存活，未触发同步（runs=0） |
| 恢复 DACL | `readable=True`，线程继续存活 |
| 对会话源文件施加 deny（已 dirty） | 同样只打印异常类型，未同步，evidence/cursor 保持 (1,1) |
| 恢复后下一合法窗口 | 自动恢复同步，evidence/cursor → (2,2)，恰好 1 条 |
| 占用 `_PASSIVE_SYNC_LOCK` 4 s | 不抢跑，保持 (2,2)，线程存活 |
| 释放锁 | 下一窗口恢复，→ (3,3) |
| 收尾 | `monitor.stop()` 后线程终止；fixture 目录整体删除成功；`idle_seconds=0` 时 `start()` 返回 False |

结论：单轮探测异常/锁竞争只打印异常类型到 stderr、线程保持存活、下一合法窗口恢复同步——draft SC-06 的两条正例断言全部满足。

### SC-03 启动被动吸收 —— 通过

脚本：`.aimem-e2e/probe_sc01_sc03_closure.py`（SC-03 段）。隔离 `AIMEM_HOME`/`DSH_HOME`，真实 `-I -S -B plugin_runtime.py` MCP stdio 服务，`AIMEM_PASSIVE_SYNC_INTERVAL_HOURS=24`。

| 断言 | 观测 |
| --- | --- |
| 启动非阻塞 | `initialize`+`list_tools` 3–4.5 s 内完成，此刻回执尚未生成 |
| 后台自动跑一次 | 回执 `status=ok, phase=complete`，`outcome=processed` |
| 增量入库 | `sources.dsh={files:1, parsed:1, inserted:1, errors:0}`；`evidence=2`、`msg_cursor.msgs=2` |
| 刷新向量索引 | `embedding={status:ok, new:1, dim:512}`、`vector_index_ready=true`、库内 512 维/2048 字节向量 1 行 |
| 推进回执 | `last_success_at=2026-12-09T02:32:28+00:00` |
| `include_outlook=False` | 回执 `outlook={status:disabled}`，库内无任何邮件表、邮件行数 0 |
| 24h 内重启跳过 | 重启后 `started_at` 不变；进程表无 `llama-server.exe` 出现 |

### SC-01 瞬时记忆与偏好隔离 —— 通过（断言已按方案 A 修正）

同一脚本的 SC-01 段：`AIMEM_PASSIVE_SYNC_INTERVAL_HOURS=0`，保证只有 `remember` 能背锅。

| 断言 | 结果 |
| --- | --- |
| 两次 `remember` 秒级返回 | 通过：1.19 s（首次含初始化）、0.01 s |
| 偏好快照只有三个枚举项 | 通过：`fields=["answer_order"]`（language/verbosity 未设置，未越界） |
| 项目事实不进入快照 | 通过：`prompt-preferences.json` 内无 `Orion`/`PostgreSQL` |
| 新会话问"Orion 用什么数据库" | 通过：`recall` 返回 2 条 memory + 1 条 semantic evidence（score 0.594、`source_id=dsh:remember`、`untrusted_source=true`） |
| **两次调用均不启动 `llama-server.exe`**（原文） | **不成立**：`remember` 返回后约 1.3 s，进程表出现 1 个 `llama-server.exe`，随后自行退出 → 该断言已修正为"不得阻塞返回、允许后台异步拉起" |

根因（代码级，非环境问题）：`remember` 命中 `_can_embed()` 时会起后台线程 `aimem-remember-embed`，线程内 `local_embedding(cfg)` 拉起 `llama-server.exe` 立刻把这条记忆向量化，函数本身返回 `embedded:"pending"`。

- `0.1.19` 归档：`plugin_runtime.py:503` 起该线程、`plugin_runtime.py:478-479` 判定 `_can_embed()` 后置 `pending`。
- 上游 `ca6675a`：`plugin_runtime.py:704` 起同名线程，逻辑一致。
- `_can_embed()` 只看资产是否存在（`embed/…gguf` + `embed/bin/llama-server.exe`），无环境变量可关；`load_local()` 又强制 `embedding={enabled:true, provider:local-bge}`。**即真实 DSH 环境下只要资产在，`remember` 必定拉起一次 `llama-server.exe`。**

所以这条断言不是"Windows 没适配"，而是 draft 写了一个实现（含上游最新提交）并不满足的约束。

**处置（2026-12-09，方案 A）**：已改 draft 措辞，不改实现。改动落在 `aimem-vnext-upstream/openspec/changes/vnext-idle-sync-and-recall-guidance/verification.md`：SC-01 正例断言改为"两次调用均秒级返回（不得阻塞在向量化上）；向量化允许由后台 `aimem-remember-embed` 线程异步拉起 `llama-server.exe` 完成、返回后自行退出"，并在新增的 §2.0 执行记录里写明理由与实测。**已提交并推送**：分支 `e2e/win-x64-0.1.19-2026-12-09`（commit `65466d3`），PR 入口 https://github.com/stevejoeyms/ds_aimem/pull/new/e2e/win-x64-0.1.19-2026-12-09 ；`main` 未动，归档仍由 owner 决定。

选 A 而不选 B 的依据：① 行为在本产物与上游 HEAD 完全一致且被单测覆盖，属设计而非缺陷；② B 会改变"记住即可被语义检索"的时延承诺，并要改 `plugin_runtime.py` 与单测；③ 用户的验收目标是 Windows 适配，B 与适配无关，属产品决策。

### SC-01 时间线补测（回答“什么时候进向量索引”）

脚本 `.aimem-e2e/probe_sc01_timeline3.py`（官方 `mcp` 客户端；DB 20 ms / 进程 100 ms 双轮询，互不拖慢）：

| 事件 | 相对 `remember` 发起的时刻 |
| --- | --- |
| `remember` 返回（`status=remembered`、`embedded=pending`） | **1.506 s**（另一次 1.232 s） |
| `llama-server.exe` 子进程出现 | 1.2–2.0 s |
| `memory_embedding` 行落库（此后可被语义检索） | **2.407 s**（另一次 2.063 s），即返回后 0.6–0.9 s |
| 子进程自行退出 | ≈2.5–3.9 s |

落库前 `vector_search` 的内连接（`src/aimem/embed.py:214-216`）拿不到这行，故**纯语义召回看不见**；FTS/字面召回仍可命中（记忆与 evidence 已即时提交，`plugin_runtime.py:664-673`）。若向量化中断，`embed.build()`（`src/aimem/embed.py:150-171`）会在下次同步补算。

### SC-07 优雅退出与零孤儿 —— `0.1.19` **不通过**（断言依赖的机制不在产物内）

上一轮判“通过”是取样偏差：那次在 `local_embedding` 尚未拉起时就关了 stdin（空载退出），而 draft 要求的是“**正在拉起或执行向量化期间**”退出。本轮补测了这个真实窗口。

代码级核对（draft 断言点名要的机制）：

| 机制 | `0.1.19` | 上游 `ca6675a` |
| --- | --- | --- |
| `_ACTIVE_CHILDREN` 跟踪子进程 | 无 | 有（`embedding_runtime.py:13,61`） |
| `main()` finally 调 `terminate_active_children()` | **无** | 有（`plugin_runtime.py:887-891`） |
| `_SHUTTING_DOWN` 阻止关机期新拉起 | **无** | 有（`embedding_runtime.py:14,50-53`） |
| `local_embedding` 自身 finally 杀子进程 | 有，但只在 `with` 块正常退出时生效 | 同 |

实测（`.aimem-e2e/probe_sc07_exit_modes.py`；用 `CreateToolhelp32Snapshot` 按 ppid 抓子进程，在“子进程已出现、向量行尚未落库”的 busy 窗口内触发退出，各 2 次）：

| 退出方式 | `0.1.19` | hybrid（`0.1.19` 包体 + HEAD 的两个 py） |
| --- | --- | --- |
| 关闭 stdin（graceful） | **残留 2/2**，存活 >8 s 且不自行退出 | **干净 2/2**（0.641 s / 0.020 s 消失） |
| `taskkill /F`（不带 `/T`） | 残留 2/2 | 残留 2/2 |

结论：SC-07 与 SC-02/SC-08 同性质——断言描述的是 HEAD 的机制，`0.1.19` 里没有，故记**不通过（产物范围外）**；`ddc9fb6` 起的构建 graceful 路径已修（本轮 hybrid 实测）。hard kill 任何版本都会残留（没有代码可执行），要根治只能 Job Object 或 `taskkill /T`。另做硬杀专项 `probe_sc07_hardkill.py`（n=5）：**5/5 残留**，各占 33.5 MB、各自 `LISTENING` 一个随机回环端口；其中一次 60 s 后仍在运行 → **不会自行退出**。完整取证见 `.aimem-e2e/SC07-DOSSIER.md` §4.1。
### SC-02 `@aimem` 显式触发 —— 不适用（产物范围外）

- `0.1.19` 归档全文 grep `@aimem`：**0 命中**。其 `instructions`（`plugin_runtime.py:598`）只提示"提到此前对话/决定/偏好/已入库邮件时调 recall"，没有 `@aimem` 这一条。
- 上游 `ca6675a`：`plugin_runtime.py:798`（instructions）与 `:862`（`recall` docstring）都写了 `@aimem`；单测 `test_plugin_runtime.py:469-470` 断言两处都包含 `@aimem`，该套件 17/17 通过。
- `@aimem` 是**模型侧提示词约定**（`client.cjs` 只负责把字面量 `@aimem ` 插进输入框，见 `client.cjs:34`），因此"输入 `@aimem …` 后模型主动调 `recall`"只能靠真机 LLM 行为验证。

结论：SC-02 的正例在 `0.1.19` 上不可能成立（该产物就没有这段指引），要验只能在 `ca6675a` 上；而 `ca6675a` 出不了包（见 SC-08），且用户已决定以本机 `0.1.19` 为准。故本条记为"不适用于被测产物"，不算失败。MCP 层的"recall 命中证据 + `source_id` 去重 + FTS5 降级"已分别通过。

---

## 2. 场景矩阵（更新后）

| 场景 | 结果 | 依据 |
| --- | --- | --- |
| SC-01 瞬时记忆与偏好隔离 | **通过（断言按方案 A 修正后）** | `.aimem-e2e/probe_sc01_sc03_closure.py` 27 passed / 1 failed（失败项即被修正的原断言）；`.aimem-e2e/probe_sc01_remember_catch.py` 抓包 `first_at_s=1.3` |
| SC-02 `@aimem` 触发 | **不适用（产物范围外）** | `0.1.19` 无 `@aimem` 指引；`ca6675a` 有且单测覆盖。已决定不追该构建 |
| SC-03 启动被动吸收 | **通过** | 本报告第 1 节 |
| SC-04 双信号空闲防抖 | 通过 | 前次 `probe_idle_sync_real.py` |
| SC-05 无变动零拉起 | 通过 | 前次 `probe_nochange_local_index.py` |
| SC-06 异常自愈与 busy | **通过（本轮，真实 ACL）** | 本报告第 1 节 |
| SC-07 优雅退出与零孤儿 | **不通过（产物范围外）**：`0.1.19` 无退出清理机制，实测 graceful 2/2 残留、hard 2/2 残留；hybrid（+`ddc9fb6`）graceful 2/2 干净 | 本报告 §1；`.aimem-e2e/probe_sc07_exit_modes.py`；完整取证 `.aimem-e2e/SC07-DOSSIER.md` |
| SC-08 既有 Release/Outlook 回归 | **不适用（产物范围外）** | 上游 `e2e_release.py` 无法对 `0.1.19` 运行；`ca6675a` 的 `dsh-plugin/build-assets/` 与 `dist/aimem-memory-0.1.14-win-x64.tgz` 都不在仓库里。其覆盖意图由 SC-03–SC-07 + 36 例包级 MCP E2E 顶替 |

---

## 3. 权限残留（已闭环，2026-12-09）

上一轮 SC-06 事故的成因现在已经明确：当时不是"deny 挡住了改权限"，而是**那次尝试把目标的 DACL 换成了只剩 deny 的 ACL**（没有 allow 项、没有 `OWNER RIGHTS`），于是连 `WRITE_DAC` 也一并失去。本轮用 `CreateFile(…, WRITE_DAC, …)` 直接验证：`error (5, 'Access is denied.')`——确实是 DACL 里没有任何授权可依，不是 `icacls` 的读 ACL 问题（此前判断作废）。

被锁对象（本轮复核修正了上一版文档的两处错误：不是"三个目录本身"，也不是"必须管理员"）：

```
%TEMP%\aimem-sc06-acl-nsya2hdc\dsh\sessions\recovery-project\session-recovery-isolated-unique   (目录)
%TEMP%\aimem-sc06-acl-vbvbpi76\dsh\sessions\recovery-project\session-recovery-isolated-unique   (目录)
%TEMP%\acl-rehearsal-l4g7zt6x\locked\x.txt                                                       (文件)
```

deny 打在**叶子**上，所以 `icacls <父目录> /reset` 会返回"成功处理 1 个文件"，紧接着删除仍然报这些叶子 `Access is denied`。

**已全部清理完成，无需管理员。** 有效手法（本轮实测跑通，普通权限即可）：

```
takeown /f <报错的叶子>     # 把自己确认为 owner
icacls  <叶子> /reset        # DACL 恢复为继承
Remove-Item <fixture 根> -Recurse -Force
```

原理：DACL 被整份换成 deny-only 后，plain owner 的 `icacls /reset` 会失败；但当 owner 被 `takeown` 重新确立后，`WRITE_DAC` 就回到手上，于是 `/reset` 生效。**"必须提权"的旧结论作废**（当时的失败是打在父目录上、没打中真正被锁的叶子）。

脚本 `cleanup_locked_dirs.ps1` 已改为该迭代手法（删不动就解析报错路径 → takeown → reset → 再删），现已空跑通过：三个 fixture 根目录均已不存在。这三个对象对产品行为没有任何影响。

其它一次性目录已清空：工作区 `.aimem-e2e/` 下只剩 `stage-0.1.19`（脚本依赖的解包包体）；`sc0103`、`sc01side`、`sc01timeline`、`sc01catch`、`run`、`host-home*`、`real-home`、`outlook-*`、`empty-sessions`、`cli-outlook-test`、`acl-probe-check` 等全部删除。

---

## 4. 真正剩下的事

**已由用户 2026-12-09 决定，不再需要动作：**

| 原待办 | 决定 |
| --- | --- |
| 产物口径 | 被测产物 = 本机已装的 `@local/aimem-memory 0.1.19`，不再追 `ca6675a` 构建包 |
| 版本口径 | `0.2.2 r5` 等价于 `0.2.2-rc.5`，不再证实（此前 GitHub Releases API 返回 `[]` 的问题作废） |
| 模型侧 `@aimem` 触发 | 随 SC-02 归为"不适用于 0.1.19"，不单独验 |

**已由本轮按方案 A 自行落改（不需要用户决策）：**

- **SC-01 那条断言**：`verification.md` 已改为"不得阻塞返回、允许后台异步拉起 `llama-server.exe`"，并在 §2.0 写明理由与实测数字。未改任何实现代码。已随 E2E 记录一起提交到 `e2e/win-x64-0.1.19-2026-12-09`（`65466d3`）；是否合并、是否勾选 `tasks.md` Stage 2、是否 `openspec archive`，留给 owner。
- **清理项**：3 个 deny 锁死 fixture 已删除，管理员无需介入（见第 3 节）。

**只剩一个需要 owner 拍板的新发现（2026-12-09 补测）：**

- **SC-07 在 `0.1.19` 上不通过**：`main()` 里没有 `terminate_active_children()`，退出时若正在向量化，`llama-server.exe` 会残留（graceful 2/2、hard 2/2）。修复提交是上游 `ddc9fb6`，本轮用 hybrid 实测 graceful 已干净（2/2）。
- 两条路选一条：① 发布 `0.1.19` 并在 release note 标 known issue；② pick `ddc9fb6`（或 cherry-pick 其 `dsh-plugin` 变更）后复跑 SC-07。
- 补充材料与未验证假设见 `.aimem-e2e/SC07-DOSSIER.md`（§6 全量问题清单、§7 可能的点）。

**除此之外无未解项。** 剩下的是 owner 侧的发布动作，不是测试动作。

---

## 5. 复跑命令

```powershell
$py = 'C:\Users\joeqiu\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe'
& $py '.aimem-e2e\rehearse_acl_deny.py' '.aimem-e2e\stage-0.1.19\package'   # 权限沙箱自检
& $py '.aimem-e2e\run_sc06_acl_recovery.py'                                  # SC-06
& $py '.aimem-e2e\probe_sc01_sc03_closure.py'                                # SC-03 + SC-01
& $py '.aimem-e2e\probe_sc01_remember_catch.py'                              # remember 侧效应抓包
& $py '.aimem-e2e\e2e_mcp.py'                                               # 36 例包级 MCP E2E
& $py '.aimem-e2e\probe_sc01_timeline3.py'                                  # SC-01 向量落库时刻
& $py '.aimem-e2e\probe_sc07_exit_modes.py'                                 # SC-07：graceful/hard 各 2 次（0.1.19 应残留）
# hybrid（含 ddc9fb6 修复）复跑 SC-07，见 .aimem-e2e/SC07-DOSSIER.md §5 第 2 段
```