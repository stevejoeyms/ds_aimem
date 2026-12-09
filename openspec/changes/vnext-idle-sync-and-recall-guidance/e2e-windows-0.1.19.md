# Windows x64 E2E 记录 + SC-07 补充取证与全量问题清单（2026-12-09）

> 本文件由本地工作区的 `.aimem-e2e/SC07-DOSSIER.md` 同步而来。文中 `.aimem-e2e/...` 指的是**本地证据目录**（含探针脚本与原始输出），未随仓库提交；需要复跑时按文中第 5 节的命令在本地重建。
>
> 结论一句话：被测产物 `@local/aimem-memory 0.1.19` 在 Windows x64 + DSH `0.2.2-rc.5` 下，8 个 draft 场景 **5 通过 / 1 不通过但属产物范围外（SC-07）/ 2 不适用（SC-02、SC-08）**；SC-07 的问题（退出时残留 `llama-server.exe`）由上游 `ddc9fb6` 修复，本轮已用 hybrid 构建验证。
> 用途：上一轮把 SC-07 判成“通过”，本轮补测后发现那是**取样偏差**；`0.1.19` 在真实窗口下会残留 `llama-server.exe`。本文档把证据、代码依据、复现命令，以及本次 E2E 遇到的全部问题与未验证假设一次性交出去，供后续模型/owner 接手。

---

## 0. 结论（先给判断）

1. **`0.1.19` 不满足 SC-07 的正例断言。** 断言要求 `main()` 的 `finally` 依次执行 `monitor.stop()` → `join_passive_sync()` → `terminate_active_children()`，且 `_SHUTTING_DOWN` 阻止关机期新拉起。这三个机制在 `0.1.19` 里**一个都没有**。
2. **实测确认**：在“向量化正在进行”的窗口内关闭 stdin，`llama-server.exe` **2/2 次残留**，存活 >8 s 且不会自行退出（占内存 + 端口）。
3. **已修复于上游** `ddc9fb6`（`fix(vnext): serialize embedding child shutdown against concurrent spawns`）。用 `0.1.19` 包体 + HEAD 的 `plugin_runtime.py` / `embedding_runtime.py` 组 hybrid 实测：graceful **2/2 干净**（子进程 0.02 s / 0.64 s 消失）。
4. **`taskkill /F` 硬杀任何版本都会残留**（没有代码可执行）。要根治只能 Job Object 或杀进程树。
5. 性质与 SC-02 / SC-08 相同：**断言描述的机制不在 `0.1.19` 产物里**，属“产物范围外”，不是 Windows 适配问题。

**因此最终口径改为**：8 个场景 → **5 通过（SC-01 按方案 A 修正断言 / SC-03 / SC-04 / SC-05 / SC-06）、1 不通过但属产物范围外（SC-07）、2 不适用（SC-02 / SC-08）**。

---

## 1. 判定标准（draft 原文）

`openspec/changes/vnext-idle-sync-and-recall-guidance/verification.md:61-63`：

- **步骤**：在 `local_embedding` **正在拉起或执行向量化期间**关闭 MCP stdin（模拟 DSH 退出/重启），等待进程退出后检查进程表。
- **正例断言**：`main()` 在 `finally` 中依次执行 `monitor.stop()`、`join_passive_sync()` 与 `terminate_active_children()`（`_SHUTTING_DOWN=True` 阻止并发新拉起）；退出后系统中**零残留**本次会话创建的 `llama-server.exe`。

---

## 2. 上一轮为什么判成“通过”（偏差在哪）

上一轮 `probe_real_mcp_stdin_close_trace.py` 是在 `remember` 的后台线程**还没跑到拉起 server 那步**时就关闭了 stdin —— 空载退出，本来就没有子进程可残留。当时的记录里也写了这句注意（“关闭 stdin 时子进程在 native 推理之前”），但没有据此下调判定。规格要的恰恰是“正在拉起或执行向量化期间”这个窗口。

---

## 3. 代码级核对

| 机制 | `0.1.19`（被测产物，`plugin_runtime.py` 34017 B） | 上游 `ca6675a`（43341 B） |
| --- | --- | --- |
| 全局跟踪子进程 `_ACTIVE_CHILDREN` | **无** | 有（`embedding_runtime.py:13,61`） |
| `main()` finally 调 `terminate_active_children()` | **无** | 有（`plugin_runtime.py:887-891`） |
| `_SHUTTING_DOWN` 阻止关机期新拉起 | **无** | 有（`embedding_runtime.py:14,50-53`） |
| `local_embedding` 自身 finally 杀子进程 | 有（`embedding_runtime.py:59-61`），**但只在 `with` 块正常退出时生效** | 有（`:91-95`） |

失效链条（`0.1.19`）：

```text
remember → 起 daemon 线程 aimem-remember-embed → with local_embedding(...) → Popen(llama-server.exe)
   ↓ 此时 DSH 关闭 MCP stdin
server.run() 返回 → 解释器退出 → daemon 线程被直接终结（不跑 finally）
   ↓
local_embedding 的 finally 永远不执行 → 子进程无人 terminate → 残留
```

---

## 4. 实测矩阵

探针：`.aimem-e2e/probe_sc07_exit_modes.py`。用 `CreateToolhelp32Snapshot` 按 **ppid** 精确定位 `remember` 拉起的 `llama-server.exe`（毫秒级，不用 `tasklist`），在“子进程已出现、`memory_embedding` 行数为 0”（即确实还在忙）的窗口内触发退出；每种组合 2 次。

| 退出方式 | `0.1.19` | hybrid（`0.1.19` 包体 + HEAD 的 `plugin_runtime.py`/`embedding_runtime.py`） |
| --- | --- | --- |
| 关闭 stdin（graceful） | **残留 2/2**，存活 >8 s | **干净 2/2**（0.641 s / 0.020 s 消失） |
| `taskkill /F`（不带 `/T`） | 残留 2/2 | 残留 2/2 |

原始输出：

```json
0.1.19:
{"graceful":[{"child_first_seen_s":2.212,"embedding_rows_at_exit":0,"child_busy_at_exit":true,"parent_exit_s":0.228,"child_gone_s":null,"child_survived_8s":true,"survivors":[36200]},
             {"child_first_seen_s":2.038,"embedding_rows_at_exit":0,"child_busy_at_exit":true,"parent_exit_s":0.224,"child_gone_s":null,"child_survived_8s":true,"survivors":[36092]}],
 "hard":    [{"child_first_seen_s":2.014,"embedding_rows_at_exit":0,"child_busy_at_exit":true,"parent_exit_s":0.364,"child_gone_s":null,"child_survived_8s":true,"survivors":[27292]},
             {"child_first_seen_s":2.018,"embedding_rows_at_exit":0,"child_busy_at_exit":true,"parent_exit_s":0.370,"child_gone_s":null,"child_survived_8s":true,"survivors":[13000]}],
 "llama_leftover_final":0}
hybrid:
{"graceful":[{"child_first_seen_s":5.706,"child_busy_at_exit":true,"parent_exit_s":0.843,"child_gone_s":0.641,"child_survived_8s":false,"survivors":[]},
             {"child_first_seen_s":5.386,"child_busy_at_exit":true,"parent_exit_s":0.272,"child_gone_s":0.020,"child_survived_8s":false,"survivors":[]}],
 "hard":    [{"child_survived_8s":true,"survivors":[38676]},{"child_survived_8s":true,"survivors":[33840]}]}
```

`llama_leftover_final: 0` —— 每次测完都把残留进程杀掉，机器上最终 0 个。

hybrid 的 `child_first_seen_s≈5.5 s`（`0.1.19` 为 `≈2.1 s`）是 HEAD 那套懒启动/空闲同步策略的差别，不是缺陷。

---

### 4.1 硬杀补测（`probe_sc07_hardkill.py`，n=5 + 60 s 存活观察）

流程就是最朴素的那条：`remember` 一条 → 轮询到 `llama-server.exe` 出现 → `taskkill /F` 杀掉 MCP 父进程（**不带 `/T`**）→ 等 8 s 看残留。每轮用独立 `AIMEM_HOME`，杀完显式清理并复核。

| 轮次 | 子进程出现 | 杀父时向量行数 | 父进程退出 | +8 s 仍存活 | WorkingSet | 监听端口 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 2.725 s | 0 | 0.021 s | 是 | 33.5 MB | 127.0.0.1:57502 |
| 2 | 2.760 s | 0 | 0.021 s | 是 | 33.6 MB | 127.0.0.1:51851 |
| 3 | 2.465 s | 0 | 0.021 s | 是 | 33.6 MB | 127.0.0.1:53911 |
| 4 | 4.602 s | 0 | 0.021 s | 是 | 33.5 MB | 127.0.0.1:55275 |
| 5 | 2.544 s | 0 | 0.021 s | 是 | 33.5 MB | 127.0.0.1:62610 |

**5/5 全部残留。** 另做一次 60 s 存活观察（`PROBE_N=1 PROBE_WAIT=60`）：残留进程 60 s 后仍在、仍 `LISTENING`（`127.0.0.1:60620`）、`WorkingSet` 33.5 MB —— **不会自行退出**，必须人工结束或重启机器。

`杀父时向量行数=0` 说明杀的时候模型还在加载、向量还没算完，正是 draft 要的那个窗口。测试结束后 `llama_leftover_final=0`（每轮都显式清理并复核）。
---

## 5. 复现命令

```powershell
$py = 'C:\Users\joeqiu\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe'
cd 'C:\Users\joeqiu\Downloads\TMP_LLM\2026-11-23 memory'

# 1) 0.1.19：graceful + hard 各 2 次
& $py '.aimem-e2e\probe_sc07_exit_modes.py'

# 2) 复现 hybrid（含修复的构建）
robocopy '.aimem-e2e\stage-0.1.19\package' '.aimem-e2e\stage-hybrid' /E /XD __pycache__
Copy-Item 'aimem-vnext-upstream\dsh-plugin\plugin_runtime.py'    '.aimem-e2e\stage-hybrid\' -Force
Copy-Item 'aimem-vnext-upstream\dsh-plugin\embedding_runtime.py' '.aimem-e2e\stage-hybrid\' -Force
Copy-Item 'aimem-vnext-upstream\dsh-plugin\sync_receipt.py'      '.aimem-e2e\stage-hybrid\' -Force
$env:PROBE_PKG="$PWD\.aimem-e2e\stage-hybrid"; $env:PROBE_MODES='graceful'; $env:PROBE_TAG='hy'
& $py '.aimem-e2e\probe_sc07_exit_modes.py'
& $py '.aimem-e2e\probe_sc07_hardkill.py'          # 硬杀专项：n=5，附残留画像
$env:PROBE_N='1'; $env:PROBE_WAIT='60'; & $py '.aimem-e2e\probe_sc07_hardkill.py'   # 60 s 存活观察

# 3) SC-01 向量落库时刻（回答“什么时候进向量索引”）
& $py '.aimem-e2e\probe_sc01_timeline3.py'
```

SC-01 时间线实测（`probe_sc01_timeline3.py`，官方 `mcp` 客户端，DB 20 ms / 进程 100 ms 双轮询）：

| 事件 | 时刻（相对 `remember` 发起） |
| --- | --- |
| `remember` 返回（`status=remembered`、`embedded=pending`） | **1.506 s**（另一次 1.232 s） |
| `llama-server.exe` 子进程出现 | 1.2–2.0 s |
| `memory_embedding` 行落库（= 可被语义检索） | **2.407 s**（另一次 2.063 s），即返回后 0.6–0.9 s |
| 子进程自行退出 | ≈2.5–3.9 s |

在落库之前，`vector_search` 的内连接（`src/aimem/embed.py:214-216`）拿不到这行，所以**纯语义召回看不见它**；FTS/字面召回仍可命中（记忆与 evidence 已即时提交，`plugin_runtime.py:664-673`）。落库失败/被杀的情况由 `embed.build()`（`src/aimem/embed.py:150-171`）在下次同步补算。

---

## 6. 本次 E2E 遇到的问题全清单

| # | 问题 | 根因 | 处置 / 现状 |
| --- | --- | --- | --- |
| 1 | 版本口径对不上（GitHub Releases API 返回 `[]`） | 发布资产未公开 | 用户定：`0.2.2 r5` ≡ `0.2.2-rc.5`，被测产物 = 本机 `0.1.19` |
| 2 | SC-01 断言“不许起 `llama-server.exe`”与实现冲突 | draft 按“零副作用”写，实现是异步向量化 | 方案 A：改 draft 断言（保留行为），理由见 `CLOSURE-2026-12-09.md` 第 1 节 |
| 3 | SC-02 `@aimem` 在 `0.1.19` 不存在 | 功能未进该产物 | 记“不适用（产物范围外）”，MCP 层行为另行通过 |
| 4 | SC-08 `e2e_release.py` 跑不起来 | 仓库内缺 `dsh-plugin/build-assets/` 与 `dist/*.tgz` | 记“不适用（产物范围外）” |
| 5 | **ACL 事故**：临时目录删不掉，`icacls /grant` 报 Access denied | 上一轮把目标 DACL 整份换成 deny-only，`WRITE_DAC` 一起丢了；文档曾误判“需要管理员” | 已闭环：`takeown /f <叶子>` → `icacls <叶子> /reset` → 删（普通权限即可）。3 个 fixture 已删净 |
| 6 | `icacls <父目录> /reset` 报“成功处理 1 个文件”但删除仍失败 | deny 打在**叶子**，reset 打在了父目录 | 改为对叶子操作；脚本 `cleanup_locked_dirs.ps1` 已按“解析报错路径→takeown→reset”迭代实现 |
| 7 | `takeown /f <dir> /d y` 报 `ERROR: /D should be specified only with /R.` | `/d` 只能与 `/r` 同用 | 单对象不用 `/d`/`/r` |
| 8 | `tasklist` 解析错 | 默认表格格式列宽不定 | 必须 `tasklist /FO CSV /NH` |
| 9 | 自写 JSON-RPC 客户端收不到 `tools/call` 响应 | 读线程超时后被丢弃 / 提前 `break` 吞行（`probe_sc01_timeline.py`、`probe_sc07_timing_hardkill.py` 的 `remember_return_s` 因此为 `null`） | 改用官方 `mcp` 客户端（`probe_sc01_timeline2/3.py`）；结论不依赖那两个 null |
| 10 | **SC-07 取样偏差**：空载退出判成通过 | 关闭 stdin 太早，没有子进程 | 补测真实窗口，判定改为不通过（本文档） |
| 11 | `openspec` CLI 未安装 | 环境缺工具 | `verification.md` 的改动只动散文，未跑 `validate --strict` |
| 12 | Outlook 相关用例必须隔离 `AIMEM_HOME` | 会触碰真实邮箱与授权 | CAC 授权已撤销，全程只跑 `outlook={status:disabled}` |
| 13 | `Config.load()` 吞掉读错误 | 实现用 except 兜底 | 排查配置类问题只能看 `stderr`/`aimem idle probe failed` 之类字样 |
| 14 | 探针首样本查 DB 报 `OperationalError` | DB 尚未创建 | 探针已容错（记录 `err:` 后继续） |

---

## 7. 可能的点（未验证假设 / 建议跟进）

按“影响 × 成本”排序：

1. **hard kill 残留无法靠应用层解决** —— 建议 DSH 侧把 MCP 子进程放进 Job Object（`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`），或在关闭会话时 `taskkill /T`。当前 `0.1.19` 与 HEAD 都会残留。
2. **`remember` 的 `pending` 没有回执通道** —— 调用方无从知道“何时可以语义检索”。建议返回 `retry_after_ms`，或提供 `embedding_status` 查询；否则用户“刚记住就问”可能落空。
3. **pending 记忆在无同步场景下可能长期缺向量** —— 若进程在向量化完成前被杀，只能等下次 `embed.build()`（`embed.py:150`）补；`AIMEM_PASSIVE_SYNC_INTERVAL_HOURS=0` 或 24 h 间隔时窗口很长。建议 `recall` 开头做一次增量 `build`。
4. **并发两个 `llama-server`** —— `remember` 后台线程与 `recall` 各起一个（`_get_embed_lock` 只串行化 `remember` 路径，`plugin_runtime.py:693`），峰值内存/端口未测。建议统一到同一个受锁管理的单实例。
5. **`0.1.19` 缺 `_SHUTTING_DOWN`** —— 关机竞态下可能“边退边起”一个新 server（HEAD 已用标志位防住）。未实测，但代码上没有防护。
6. **建议把 SC-07 拆成两条**：graceful（可保证零残留）与 hard kill（应用层不可保证），否则下个读者还会按“绝对零残留”验收而反复翻车。
7. **spec 措辞与实现的对齐** —— SC-01 已按方案 A 修正，建议在 spec 里显式写明“向量化允许异步”，减少同类误判。

---

## 8. 给下一个模型的动作清单

- **若发布 `0.1.19`**：release note 标 known issue —— “退出 DSH 时若正在向量化，可能残留 1 个 `llama-server.exe`（数秒后可手动结束，或重启 DSH 后消失）”。
- **若必须满足 SC-07 graceful**：pick `ddc9fb6`（或 cherry-pick 该 commit 的 `dsh-plugin` 变更），再用本文档第 5 节的第 2 段命令复跑，期望 `child_survived_8s=false`。
- **若要彻底**：Job Object 方案（见本文档第 7 节第 1 条）。
- 其它待 owner 动作：`verification.md` 与本记录已提交并推送（分支 `e2e/win-x64-0.1.19-2026-12-09`，`main` 未动）；剩下 `tasks.md` Stage 2 勾选与 `openspec archive`（两个 change）。