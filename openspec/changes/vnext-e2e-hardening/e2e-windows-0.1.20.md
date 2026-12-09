# Windows x64 实机 E2E：`vnext-e2e-hardening`（0.1.20 候选）

> 执行日期：2026-12-09（Asia/Shanghai）  
> 目标提交：`a378733`（`origin/main`，含 SC-07 Job Object / embed 锁 / recall 补齐 / `retry_after_ms`）  
> 宿主：Windows x64 + DSH Desktop `0.2.2-rc.5`，内置 Python 3.12.14 x64  
> 被测产物：本地构建的 `0.1.20` 候选包（构建方式见第 1 节，非官方发布件）  
> 复跑脚本：`e2e-probes/`（本文件同目录），原始输出见第 7 节命令回显

## 0. 结论

| 项 | 判定 | 一句话证据 |
| --- | --- | --- |
| SC-07b 硬杀零残留 | **通过** | `taskkill /F` 后子进程 15–24 ms 消失，5/5 零残留；33.5 MB + LISTENING 的服务窗口 2/2 也是 16 ms |
| SC-09 `retry_after_ms` | **通过** | `remember` 1.087–1.467 s 返回，`embedded=pending` + `retry_after_ms=2000` |
| SC-09 recall 串行化 | **通过** | 5 ms 采样峰值恒为 1；两次 spawn 之间 25 ms 空档，从不重叠 |
| SC-09 崩溃后补齐 | **通过** | 崩溃时 `memory_embedding` 0 行；重启后只调 `recall`，行数 0→1 且命中该条 |
| 降级路径（持锁超时） | **通过但慢** | 持锁时 `recall` 阻塞 15.015 s 后降级为 FTS，期间 0 次拉起；见 F1 |
| 回归 SC-01 / SC-05 / SC-07 graceful | **通过** | 数字与上一轮 0.1.19 一致（第 5 节） |

两个需要 owner 知悉的判断点：**F1**（`recall` 最坏阻塞 15 s，建议 2–3 s）与 **F2**（Stage 1 单测在带内置 BGE 的 Windows 包内会失败 1 例，属测试假设而非产品缺陷）。其余为建议级。

## 1. 环境与构建

| 项 | 值 |
| --- | --- |
| 宿主 | Windows 10/11 x64（同上一轮 0.1.19 E2E 机器） |
| DSH Desktop | `0.2.2-rc.5` |
| Python | `C:\Users\joeqiu\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe`（3.12.14 x64） |
| 基础包 | `aimem/dist/.stage-aimem-0.1.18/package`（vendor、`embed/`、licenses 未变） |
| 源树 | `git archive a378733` → `.aimem-e2e/src-main-a378733` |
| 产物 | `.aimem-e2e/stage-0.1.20/package`（2355 个文件） |
| 构建脚本 | `.aimem-e2e/build_hardening.py`（与 `build_vnext.py` 同法：覆盖 `src/aimem/*.py` + `dsh-plugin/*`，版本置 0.1.20） |
| `plugin_runtime.py` | sha256 前 16 位 `c0f26c394e75dcd1`（46 110 B，= `a378733` blob） |
| `embedding_runtime.py` | sha256 前 16 位 `9a33768a44e05f45`（7 247 B，= `a378733` blob） |

说明：`stage-0.1.19/package` 里的两个 runtime 文件被构建期剥离过注释，因此**不能**用「覆盖单文件」的 hybrid 方式冒充新版本；本轮改为从 `a378733` 源树整体重建，避免再次出现「测的是混合体」的争议。

调用方式：直接用 `plugin_runtime.py` 的 MCP stdio 入口（`python -I -S -B plugin_runtime.py`）+ 包内 `vendor/mcp` 官方客户端，与 DSH 宿主调插件是同一条路径；**本轮未在 DSH Desktop 聊天面板里做人工点击复核**（上一轮 0.1.19 做过一次真宿主 `recall`，本轮以脚本化为准）。

## 2. Stage 1 门禁（Windows 侧复跑）

| 命令 | 结果 |
| --- | --- |
| `python -B -m unittest test_plugin_runtime -v`（在候选包内，`PYTHONPATH` 指向包根/src/vendor） | **21 例，20 通过，1 失败** |
| `node --test client.test.cjs index.test.mjs`（包内） | **5 通过，0 失败** |
| `openspec validate vnext-e2e-hardening --strict` | 未在本机执行（本机未安装 openspec CLI） |

唯一失败：`test_remember_instant_preference_and_tombstone` 断言 `embedded == "disabled"`，实得 `"pending"`。

- 原因：`LocalApi._can_embed()` 只看 `base_url` 或包内是否存在 `embed/bge-small-zh-v1.5-q8_0.gguf` + `embed/bin/llama-server.exe`，不看 `cfg.embedding["enabled"]`。仓库在 macOS 上跑（无 `embed/` 资产）所以是 `disabled`；Windows 正式包一定带 BGE，所以必然是 `pending`。
- 反证：把 `plugin_runtime.ROOT` 指到一个空目录后，该用例单独运行 **OK**（1.144 s）。因此是**测试假设**（默认无嵌入资产），不是产品缺陷。
- 建议：该用例显式 `mock.patch.object(plugin_runtime, "_can_embed", return_value=False)`，或断言 `in ("disabled", "pending")` 并单独校验 `retry_after_ms`。

> 另一处观察：该用例失败时后台线程打印了 `aimem remember embed failed: AssertionError`——因为用例为了证明「remember 不同步拉起服务」把 `local_embedding` 换成抛异常的桩，而新增的异步线程确实走到了那里。异常被 `_embed_one` 的 `except Exception` 吞掉，服务不受影响，但日志里会出现一行吓人的字样。

## 3. SC-07b：硬杀（`taskkill /F`，无 `/T`）零残留

### 3.1 首见即杀（n=5，子进程刚 spawn、9 MB、尚未加载模型）

| run | 子进程 PID | 首见 s | 杀前 `memory_embedding` 行 | 父进程退出 s | 子进程消失 s | 残留 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 35404 | 4.138 | 0 | 0.020 | **0.015** | 无 |
| 2 | 33180 | 3.640 | 0 | 0.024 | **0.019** | 无 |
| 3 | 32512 | 4.270 | 0 | 0.028 | **0.024** | 无 |
| 4 | 2440 | 4.097 | 0 | 0.020 | **0.015** | 无 |
| 5 | 31048 | 3.639 | 0 | 0.024 | **0.019** | 无 |

### 3.2 服务窗口内硬杀（n=2，33.5 MB、已 LISTENING、向量行仍为 0）

这是 0.1.19 上最容易漏的那种窗口：子进程已加载模型并监听端口，请求正在飞行中。

| run | 子进程 PID | 监听端口 | 杀前 RSS | 杀前行数 | 父进程退出 s | 子进程消失 s | 残留 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 31648 | 127.0.0.1:54743 | 33.5 MB | 0 | 0.021 | **0.016** | 无 |
| 2 | 34480 | 127.0.0.1:63403 | 33.5 MB | 0 | 0.021 | **0.016** | 无 |

对比上一轮 0.1.19 同窗口：**5/5 存活**，杀后 8 s 仍在，其中一次 60 s 采样仍在 LISTENING（见 `vnext-idle-sync-and-recall-guidance/e2e-windows-0.1.19.md` 第 4.1 节）。

判定：`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` 在真实 Windows 上生效，且是**毫秒级**回收（16–24 ms），比需求写的「2 s 内」宽裕两个数量级。

### 3.3 优雅退出回归（n=2）

| run | 父进程退出 s | 子进程消失 s | `llama-server` 残留 |
| --- | --- | --- | --- |
| 1 | 0.238 | 0.087 | 无 |
| 2 | 0.221 | 0.018 | 无 |

`terminate_active_children()` 路径未被 Job Object 破坏。

## 4. SC-09：回执、串行化、崩溃补齐

### 4.1 `remember` 回执

| 调用 | RTT | `embedded` | `retry_after_ms` |
| --- | --- | --- | --- |
| A/B 场景 | 1.087–1.307 s | `pending` | 2000 |
| 崩溃场景（会话 A） | 1.1 s 级 | `pending` | 2000 |
| 首次同步重叠场景 | 1.467 s | `pending` | 2000 |

语义正确：只写库、不等向量化；提示值稳定为 2000，调用方可据此决定何时重问。

### 4.2 串行化（同一会话里 `remember` 后立刻 `recall`）

5 ms 采样的 `llama-server.exe` 计数事件（相对采样起点）：

```
5.171  0     # 起点
6.274  1     # remember 的后台线程拉起（加载 0.75 s）
7.022  0     # 该子进程退出，锁释放
7.047  1     # recall 拿到锁后自己拉起（0.86 s 后退出）
7.903  0
```

- 峰值并发 **1**（166 次采样），两次 spawn 间隔 25 ms，**从不重叠**。
- 采样线程 sleep 5 ms，单次 Toolhelp 快照本身约 5–10 ms，实际节奏约 10–20 ms/次；这不影响判定——真正重叠会持续数百毫秒（两次 spawn 间隔 25 ms 都能被分开记录）。
- `recall` RTT 1.634 s：其中约 0.7 s 是在等 `remember` 线程释放锁，符合「最多等一个短会话」的设计。
- 该条记忆在 `recall` 的 `memory` 结果里按 `memory_id` 命中。

### 4.3 崩溃恢复：只调 `recall` 也能补齐

步骤：会话 A `remember` → 子进程出现 → `taskkill /F` 父进程（向量行 0）→ 同一 `AIMEM_HOME` 起会话 B → 只调 `recall`。

| 指标 | 值 |
| --- | --- |
| 杀 → 子进程消失 | 0.371 s（含 `taskkill` 自身启动开销） |
| 崩溃后 `memory_embedding` | `[total 0, 该记忆 0]` |
| 崩溃后 `llama-server` 残留 | 0 |
| B 会话 `recall` RTT | 2.265 s |
| `recall` 前 / 后行数 | `[0, 0]` → `[1, 1]` |
| `recall` 是否命中该记忆 | 是（`missing_kg_eids`/`vector_search` 路径） |
| 采样峰值并发 | 1 |

说明补齐确实发生在 `recall` 内：崩溃时那行没有任何向量，B 会话除了 `recall` 没有做别的事，行数是调用后才从 0 变 1 的。

### 4.4 持锁超时降级（进程内、同一份包代码）

worker 线程先占住 `_get_embed_lock()` 20 s，主线程调 `recall`：

| 指标 | 值 |
| --- | --- |
| 阻塞时长 | **15.015 s**（= `_acquire_embed_lock(timeout=15.0)`） |
| 返回结果 | 正常 dict，`abstained=false`，FTS 命中那条记忆 |
| 期间拉起 `llama-server` | **0** |
| 锁释放后对照 `recall` | 0.618 s |
| 异常 / 死锁 | 无 |

即：降级链路是**通的**，但代价是交互式 `recall` 最长静默 15 s。见 F1。

### 4.5 首次同步与 `remember`/`recall` 重叠（150 个会话文件）

| 指标 | 值 |
| --- | --- |
| `remember` RTT | 1.467 s（`pending`） |
| 紧接着 `recall` RTT | 2.476 s（等同步释放锁） |
| 同步收据落地 | 6.041 s，`status=ok / outcome=no_change / phase=complete` |
| 采样峰值并发 | 1 |
| 结束后残留 | 0 |
| 收据落地后 `status` 仍可响应 | 是 |

没有出现「同步持 DB 锁等 embed 锁、remember 持 embed 锁等 DB 写」的锁序反转死锁。

## 5. 回归（上一轮已通过的场景）

| 场景 | 上一轮（0.1.19） | 本轮（0.1.20 候选） |
| --- | --- | --- |
| SC-01 `remember` 返回 | 1.232 / 1.506 s | 1.191 / 1.496 s |
| SC-01 向量行落库 | 2.063 / 2.407 s | 2.031 / 2.372 s |
| SC-01 子进程起止 | 1.2–2.0 s / ≈2.5–3.9 s | 0.899–2.068 s / 3.044–3.563 s |
| SC-05 无变动同步 | `ok` / `no_change` / 0 拉起 | `ok` / `no_change` / 0 拉起（`server_start_forbidden_and_skipped=true`） |
| SC-07 优雅退出 | 干净 | 干净（第 3.3 节） |

SC-01 断言按上一轮修正后的口径（非阻塞返回 + 允许异步 spawn）判定，仍然通过。

## 6. 问题清单与「可能的点」

| 编号 | 级别 | 内容 | 建议 |
| --- | --- | --- | --- |
| F1 | **P2** | `recall` 在等不到 embed 锁时会静默阻塞 **15 s**（4.4 节实测 15.015 s）。若用户在首次全量索引期间提问，交互侧就是「卡住 15 秒」。设计文档写的默认值是 5.0，调用点用的是 15.0（F8）。 | 交互路径建议 `timeout≈2.0–3.0`（宁可降级到 FTS，也不要静默）；或先 `acquire(blocking=False)` 试一次，失败即降级。 |
| F2 | P3 | Stage 1 单测在带内置 BGE 的 Windows 包内必失败 1 例（第 2 节）：断言假设了「没有嵌入资产」。CI 在 macOS 跑所以看不见。 | 该用例 mock `_can_embed`；或按资产存在与否分支断言。 |
| F3 | P3 | `_catchup_pending_remember_embeddings(limit=10)` 是「每次 `recall` 最多补 10 行」，且 `ORDER BY recorded_at DESC`。崩溃积压 >10 行时，老记忆要经过多次 `recall` 才补齐。 | 可接受；若要一次补完，改为在 `sync` 阶段兜底（已有 `_has_unembedded_active` 触发）。 |
| F4 | P3 | 补齐只在「`can_embed` 且 `base_url` 可用」时执行。本地场景由 `local_embedding` 在上下文内写入 `base_url`，因此成立（已实测）；**远程 endpoint 场景本轮未测**（无可用远程嵌入服务）。 | 若有远程嵌入用户，补一条实机用例。 |
| F5 | P3 | `_assign_child_to_job()` 的失败是**完全静默**的（`except Exception: return False`）。若宿主策略拒绝 `AssignProcessToJobObject`（例如 MCP 已被放进不允许嵌套的 Job），行为退化回 0.1.19，但现场没有任何痕迹。 | 失败时向 stderr 打一行一次性告警（带 Win32 错误码），不影响功能。 |
| F6 | P3 | Job Object 只在 `os.name == "nt"` 下启用；Windows 容器/Wine/以服务身份运行等未验证。 | 记录为未验证面即可。 |
| F7 | P4 | 硬杀后 `dsh_chat` 行会暂时「无向量」：`vector_search` 的 INNER JOIN 看不到它，但 `memory_search`（FTS）能看到。若用户此后既不 `recall` 也不 `sync`，语义检索一直缺这条。 | 已被 4.3 的 `recall` 补齐覆盖，属可接受窗口。 |
| F8 | P4 | 文档漂移：`design.md` 第 2 节写 `_acquire_embed_lock(timeout: float = 5.0)`，`recall` 实际传 15.0。 | 已在 `design.md` 加一行说明实际取值。 |
| F9 | P4 | `test_plugin_runtime.py` 里 `_make_cfg()` 把 `cfg.embedding` 设成 `{"enabled": False}`，但 `_can_embed()` 不看这个字段，容易让后来者误以为「关掉 enabled 就不嵌入」。 | 在 `_can_embed()` 上加注释，或在 `_make_cfg` 里直接 mock。 |

## 7. 复跑

```powershell
$py = "C:\Users\joeqiu\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe"
$env:PROBE_PKG = "$PWD\.aimem-e2e\stage-0.1.20\package"

# SC-07b 首见即杀 n=5 / 服务窗口硬杀 n=2
$env:PROBE_N="5"; & $py -B .aimem-e2e\probe_sc07b_jobkill.py
$env:PROBE_N="2"; $env:PROBE_HOLD="0.3"; & $py -B .aimem-e2e\probe_sc07b_jobkill_busy.py

# SC-07 优雅退出
$env:PROBE_MODES="graceful"; & $py -B .aimem-e2e\probe_sc07_exit_modes.py

# SC-09 回执 / 串行 / 崩溃补齐；持锁降级；同步重叠
& $py -B .aimem-e2e\probe_sc09_hardening.py
& $py -B .aimem-e2e\probe_sc09_locktimeout.py
& $py -B .aimem-e2e\probe_sc09_sync_overlap.py

# 回归：SC-01 时间线 / SC-05 无变动
& $py -B .aimem-e2e\probe_sc01_timeline3.py
$env:AIMEM_UPSTREAM_SOURCE="$PWD\.aimem-e2e\src-main-a378733"
& $py -B .aimem-e2e\probe_nochange_local_index.py $env:PROBE_PKG .aimem-e2e\sc05b\aimem
```

> 探针把 `PKG` 默认指向 `.aimem-e2e/stage-0.1.20/package`，可用 `PROBE_PKG` 覆盖；`probe_nochange_local_index.py` 需要 `AIMEM_HOME` 下已有 `config.json`（`sources` 为空），否则会把真实机器上的 sources 一起同步进来（本轮踩过一次，见第 8 节）。

## 8. 本轮踩到的坑（给复跑的人）

1. **不要用 hybrid 覆盖单文件**：`stage-0.1.19/package` 的 runtime 文件被剥离过注释，覆盖会得到「混合体」。从目标提交整体重建。
2. **`probe_nochange_local_index.py` 必须给隔离 `config.json`**：只设 `AIMEM_HOME` 不够，`Config.load()` 的默认 sources 会把 `~/.codex`、`~/.kiro`、真实 dsh 会话一起拉进来（本轮第一次跑就同步了 61+63+129 个文件并读了 4 封邮件进临时库）。
3. **子进程生命周期只有 0.6–0.9 s**：`PROBE_HOLD=0.3` 才能抓到「33.5 MB + LISTENING + 行数 0」的窗口；`0.8` 就已经错过（embedding 已落库、子进程自然退出）。
4. **`remember` 到子进程 spawn 有 3.5–4.4 s 的固定延迟**（0.1.19 也是 2.5–4.6 s），不是本轮引入的；测时不要用「发送即计时」去推断 spawn 时刻，按 Toolhelp 首见时间算。
5. **`spawn_marks` 这类派生计数会骗人**：第一版采样器把「数量变化」算错了，显示 1 次 spawn；改成记录 `(t, n)` 变化事件后才是 2 次（4.2 节）。计数结论要保留原始事件，不要只留聚合值。

## 9. 待 owner 动作

1. **F1 拍板**：交互路径的锁等待上限是否从 15 s 收到 2–3 s（会影响「同步进行中提问」的体验，不影响正确性）。
2. Stage 2 收尾后归档：`openspec archive vnext-e2e-hardening`（以及上一轮遗留的 `vnext-idle-sync-and-recall-guidance`、`vnext-chat-memory-sync`）；本机无 openspec CLI，未执行。
3. 发版：`0.1.20` 需要按正式流程出包（本轮是本地候选包），并在 release note 里点名 SC-07 硬杀修复。
