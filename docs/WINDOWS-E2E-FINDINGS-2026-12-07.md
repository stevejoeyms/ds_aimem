# aimem vNext Windows E2E 发现与修复单

- 分支/提交：`feat/vnext-openspec` @ `ed5384c`（本地 clone：`aimem-vnext/`）
- 验证环境：Windows x64 · Python 3.12.14（DSH 自带）· DSH 0.2.2-rc.5 · Node 26 · Office 365 x64 16.0.20430.20264（经典 Outlook COM）
- 验证方式：单测 + 从 tgz 解包的 MCP stdio E2E + DSH headless 真实宿主 E2E + 真实 Outlook COM + 真实 0.1.18 台账快照兼容
- 结论：**核心链路可用，但不建议现在 archive**。P1 共 4 项（2 个产品行为、1 个 Windows 测试阻断、1 个文档口径矛盾），P2 共 5 项，P3 共 1 项。
- 证据留档：`.aimem-e2e/`（`e2e-mcp.log`、`host-remember.jsonl`、`host-recall.jsonl`、`recall_probe.py`、`cos_probe.py`、`graph_probe.py`、`build_vnext.py`）

> 给修复者的边界：**不要读写 `C:/Users/joeqiu/.aimem` 真实台账，不要改 `~/.dsh/profiles/desktop`，不要收发/删除用户其它邮件**。所有验证用 `AIMEM_HOME` 指向临时目录；Outlook 只允许自建临时子文件夹并删除。

---

## 0. 本次 E2E 实际跑出的结果（基线，修复后需保持）

| 项 | 结果 |
|---|---|
| `test_ledger + test_v11` | 20/20 |
| `unittest discover -s src/aimem/tests` | 205 通过，3 skip（2 个未装可选 `mcp` extra、1 个未开符号链接权限） |
| 之前 macOS 跳过的 4 个用例 | 在 Windows 全部真实执行通过（evidence_retrieval / document_directory / document_local_worker / local_embed） |
| `dsh-plugin` Python | 修前 3 ERROR + 2 通过 → 修后 5/5（见 E2E-03） |
| Node | `client.test.cjs + index.test.mjs` 5/5；`document-panel.test.cjs` 5/5（依赖兄弟目录 jsdom，见 E2E-07） |
| MCP stdio E2E | 36/36（工具注册/只读注解/remember/快照/被动同步/BGE/Outlook 召回/tombstone/降级） |
| 真实 BGE | `llama-server.exe` 真实拉起，512 维索引正常 |
| DSH headless 宿主 | 模型真实调用 `mcp__aimem_local__remember`，落库 + 快照 + 新会话注入均验证 |
| Outlook COM | 8/8（授权/读取/召回/越界拒绝/revoke/清理） |
| 真实 0.1.18 台账快照 | 247 条 active 正常读取，无迁移异常 |

---

## 1. 如何复现（修复者用）

### 1.1 Python / Node 回归

```powershell
$py = 'C:/Users/joeqiu/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe'
cd 'C:/Users/joeqiu/Downloads/TMP_LLM/2026-11-23 memory/aimem-vnext'

$env:PYTHONPATH='src'
& $py -B -m unittest aimem.tests.test_ledger aimem.tests.test_v11 -v
& $py -B -m unittest discover -s src/aimem/tests -v
& $py -B -m unittest discover -s dsh-plugin -p "test_*.py" -v

node --test dsh-plugin/client.test.cjs dsh-plugin/index.test.mjs
node --test dsh-plugin/document-panel.test.cjs   # 需要 jsdom，见 E2E-07
```

### 1.2 构建一个可被 DSH 加载的验证包

官方 `dsh-plugin/build_release.py` 当前不能直接产出完整包（见 E2E-10），本次用脚本 `.aimem-e2e/build_vnext.py`：
以 `aimem/dist/.stage-aimem-0.1.18/package` 为基线，叠加 `aimem-vnext/src/aimem/**/*.py` 与 `dsh-plugin/{plugin_runtime.py,embedding_runtime.py,index.js,client.cjs,document-panel-host.js,sync_receipt.py,README.md,cordis.patch.yml,icon.svg}`、`document-panel.cjs -> client.document-panel.js`，版本改 `0.1.19`，确定性 gzip tar。
产物：`aimem-vnext/dist/aimem-memory-0.1.19-win-x64.tgz`（sha256 `3a50ede7832149d0c4d9698a40c4e9f9b542500c6ac59680882ea7f2eb020084`）。

### 1.3 MCP stdio E2E（无需 Desktop）

```powershell
$py = 'C:/Users/joeqiu/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe'
$env:PYTHONUTF8='1'; $env:PYTHONIOENCODING='utf-8'
& $py -I -B '.aimem-e2e/e2e_mcp.py' 'aimem-vnext/dist/aimem-memory-0.1.19-win-x64.tgz'
# 断言：36 PASS / 0 FAIL；日志 .aimem-e2e/e2e-mcp.log
```

### 1.4 DSH headless 真实宿主 E2E

已装好的隔离 profile：`C:/Users/joeqiu/.dsh/profiles/aimem-e2e`（0.1.19 已安装，`@deepseek-ai/dsh-base + dsh-headless + @local/aimem-memory`）。

```powershell
$env:AIMEM_HOME = (Resolve-Path '.aimem-e2e/host-home/aimem').Path
$env:DSH_INSTALL_DIR = (Resolve-Path 'ds_plugin-win-mvp/.gate/dsh-host/node_modules/@deepseek-ai/dsh').Path
# 从 ~/.dsh/.credentials.yaml 读取 DNOVA_API_KEY 到环境变量（不要打印）
$dsh = 'ds_plugin-win-mvp/.gate/dsh-host/node_modules/.bin/dsh.cmd'
& $dsh --profile aimem-e2e --patch '.aimem-e2e/provider.patch.yml' --approval-policy never --json '请先调用 mcp__aimem_local__remember 记住这条偏好：以后回答先给结论再展开。参数 kind=preference, key=answer_order, value=先给结论再展开。完成后只回复：已记住。'
```

替换包后重装：
```powershell
& $dsh plugin --profile aimem-e2e remove @local/aimem-memory
& $dsh plugin --profile aimem-e2e add '<新 tgz 绝对路径>'
```

### 1.5 Outlook COM

本次脚本/报告在 `.aimem-e2e/outlook-vgpcbt/`（`mcp-report.json`、`make-test-mail.ps1`、`cleanup.ps1`）。要点：
- 在 Inbox 下自建 `aimem-e2e-<ts>`，`CreateItem(0)` -> 设 Subject/Body -> `Save()` -> `Move(子文件夹)`（不发送）。
- `outlook browse` -> `outlook select --folder "<账户>/Inbox/aimem-e2e-<ts>" --recent-only` -> `outlook check --resolve`。
- MCP：`sync_now({"include_outlook": true})` -> `recall` / `email_evidence_recall`。
- 结束必须删除自建文件夹，并确认 `residual=[]`。

---

## 2. 问题总表

| ID | 级别 | 类型 | 一句话 | 状态 |
|---|---|---|---|---|
| E2E-01 | P1 | 产品行为 | remember 后、下一次 sync 前，自然语言 recall 查不到新记忆 | 待修 |
| E2E-02 | P1 | 数据正确性 | Outlook `recent_only` 入库时间戳整体 +8h（本地时间贴 UTC） | 待修 |
| E2E-03 | P1 | 测试/CI | `test_plugin_runtime.py` 在 Windows 上 3 ERROR（清理顺序） | 已在工作区修好，待提交 |
| E2E-04 | P1 | 文档/口径 | README/STATUS 仍写“LLM 事实不会自动生效”，与 `digest` 新逻辑矛盾 | 待修 |
| E2E-05 | P2 | 召回质量 | `MIN_SEMANTIC_SCORE=0.8` 对 bge-small-zh 过高，证据级语义融合几乎不触发 | 待定 |
| E2E-06 | P2 | 图谱质量/契约 | `memory_graph()` 不传 node 恒空；真实图谱节点名被 JSON/代码片段污染 | 待修 |
| E2E-07 | P2 | 测试环境 | `document-panel.test.cjs` 从兄弟目录解析 jsdom，干净 clone/CI 必失败 | 待修 |
| E2E-08 | P2 | 可靠性 | 启动被动同步与显式 sync 抢锁、失败无退避、可能自动产生 LLM 费用 | 待修 |
| E2E-09 | P3 | 噪声 | vendor jieba 每次启动 3 条 `SyntaxWarning` 污染 MCP stderr | 待修 |
| E2E-10 | P2 | 打包 | `build_release.py` 漏 document panel 文件；版本号 0.1.13/0.1.18 不一致 | 待修 |

---

## 3. 逐项详情

### E2E-01（P1）remember 之后、sync 之前，自然语言 recall 查不到

**现象（宿主实测，非模拟）**
1) remember 成功：`{"status":"remembered","memory_id":"155d08df14614c2962c3","preference_snapshot_updated":true}`，快照文件出现“顺序：先给结论再展开”。
2) 新会话问“我之前说过关于回答顺序的偏好吗？先调用 recall”，模型调用 `recall({"query":"回答顺序偏好","limit":3})`，返回 `{"memory":[],"abstained":true}`；模型据此回答“台账里没有记录”，但同一条会话的系统提示里明明注入了这条偏好。证据：`.aimem-e2e/host-recall.jsonl`。

**根因**
- `remember()`（`dsh-plugin/plugin_runtime.py`，`LocalApi.remember`）只写 SQLite + FTS + 偏好快照，**不建向量**（有意的写路径设计）。
- `MemoryStore.search()`（`src/aimem/ledger.py`）FTS5 匹配是把 query 分词后用**隐式 AND** 连接：`"回答" "顺序" "偏好"`，记忆文本是“user 偏好 先给结论再展开”，只命中“偏好”，于是整条不返回。
- 兜底 LIKE 只把 query 按**空格**切词（`re.split(r"\s+", q)`），中文整句是一个词，`%回答顺序偏好%` 也匹配不到。
- `recall()` 的语义层只对 `memory_embedding` 里已索引的行生效；`refresh_local_index`（BGE）要等下一次 `sync_now`/被动同步才跑。所以最长 24h 的空窗。

**最小复现（不依赖宿主）**
```python
# AIMEM_HOME 指向临时 home；先 remember
api.remember("以后回答先给结论再展开", kind="preference", key="answer_order", value="先给结论再展开")
api.recall("回答顺序偏好")      # -> memory: []   X
api.recall("偏好")              # -> 命中          OK
# 跑一次 refresh_local_index(cfg)（会拉起本地 BGE）后
api.recall("回答顺序偏好")      # -> 命中          OK
```
实测（`.aimem-e2e/recall_probe.py`）：嵌入前 `回答顺序`/`回答顺序偏好`/`我偏好怎么回答` 全空；嵌入后全部命中。

**修复建议（按优先级）**
1. `remember` 返回前/后做**非阻塞**补索引：daemon 线程里用同一个 `cfg` 起 `local_embedding`，只对这条 `memory_id` 调一次 `_embed_texts` 写入 `memory_embedding`（不要全量 `build()`，避免慢）。失败只记 stderr，不影响 remember 返回；返回体可把 `embedded` 改成 `"pending"`/`"done"`。
2. 同时修 `MemoryStore.search()` 的中文兜底：FTS 无结果且 query 有多个 token 时，用 **OR** 查 `memory_fts` 或 `LIKE` 每个 token，按命中 token 数排序（至少 1 个命中就返回）。这能在 BGE 不可用时也保住基本可用性。
3. 不建议把 BGE 放进同步写路径（违背“<5s 秒回”目标）。

**验收**
- 单元：remember 后立刻 recall 一个不含原文字面 token 的同义问法，必须命中；remember 耗时不因补索引而 > 200ms（异步线程）。
- MCP E2E：新增“remember -> 立即 recall（换词）-> memory 非空”用例。
- 宿主：重跑 1.4，模型必须能答出“先给结论再展开”。
- 失败路径：BGE 起不来时 remember 仍成功、recall 仍能靠 OR 兜底命中。

---

### E2E-02（P1）Outlook `recent_only` 时间戳 +8h

**现象**
邮件真实本地时间 `2026-12-07 14:41:47 +08:00`（= `06:41:47Z`），入库 evidence `ts="2026-12-07 14:41:47.956000+00:00"`；同一次同步 `finished_at=06:44:09Z`，即证据时间比同步完成还晚 8 小时。`email_search` 的 `received`、由邮件自动提升的记忆 value 里也是这个错时间。

**根因**
`src/aimem/email/outlook_com.py` 的 `read()`：
```python
received = _received_utc(item) if _window is not None else item.ReceivedTime
```
默认插件同步（没有 `plugin_outlook_history_from`）走 `recent_only` -> `window=None` -> 取 `item.ReceivedTime`。pywin32 返回的 `ReceivedTime` 是**本地 naive datetime**，后续按 UTC 序列化，于是整体偏移本机时区（本机 +08:00）。文件头注释和 `_received_utc()` 文档字符串已经警告过这个坑，但只修了回填路径。

**修复建议**
```python
# 统一走 MAPI UTC 属性；属性不可用时再按本地时区换算，绝不直接当 UTC
try:
    received = _received_utc(item)
except Exception:
    received = item.ReceivedTime
    if received is not None and received.tzinfo is None:
        received = received.astimezone()          # naive -> 本机时区
    if received is not None:
        received = received.astimezone(timezone.utc)
```
同时检查 `read()` 里 `_window` 的比较（要求 aware datetime）和 `EmailFull.received` 的序列化。

**验收**
- 单测：fake item 的 `ReceivedTime` 为本地 naive，`PropertyAccessor` 返回 UTC；断言 `EmailFull.received` 的 UTC 与真实一致（容差 < 2s）。
- MCP E2E：`sync_now(include_outlook=true)` 后 evidence.ts 落在 `[started_at-5min, finished_at]` 内，不能晚于 finished_at。
- 真实 Outlook：重跑 1.5，`email_search` 的 `received` 与 Outlook 界面时间一致。

---

### E2E-03（P1）Windows 下 `test_plugin_runtime.py` 3 个 ERROR（已修，待提交）

**现象**
`unittest discover -s dsh-plugin -p "test_*.py"` 在 Windows 上 3 ERROR：
`PermissionError: [WinError 32] ... \tmpXXXX\aimem.db`，发生在 `TemporaryDirectory.__exit__` 清理时。

**根因**
测试用 `self.addCleanup(api.conn.close)`，但 `addCleanup` 在测试方法返回后才执行，`with tempfile.TemporaryDirectory()` 先退出；POSIX 可删已打开文件，Windows 不行。对照实验：改成 `TemporaryDirectory(ignore_cleanup_errors=True)` 后 3/3 通过，证明断言逻辑本身没问题。

**当前工作区已改（未提交）**
4 处（3 个测试 + `test_passive_sync_cooldown_and_concurrency`）：
```diff
-with tempfile.TemporaryDirectory() as tmp:
+with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
```
回归：`Ran 5 tests ... OK`。

**更彻底的修法（建议顺手做）**
把 `api.conn.close()` 放进测试体的 `finally` / `contextlib.closing`，不要依赖 `addCleanup` 晚于目录清理；`ignore_cleanup_errors` 只作为保险，避免临时目录堆积。

**验收**
- Windows：5/5 通过，且失败用例也能正常清理临时目录。
- 不能只在 macOS 上验证。

---

### E2E-04（P1）文档口径与新代码矛盾（安全相关）

**矛盾点**
- `docs/STATUS.md`：“LLM 提取的事实不自动生效…`digest` 不会自动晋级 `llm:*` 候选”；“插件的主工具面没有登记 `memory_graph`”；“本次验证 203 项…未运行真实邮箱或 Desktop”。
- `dsh-plugin/README.md`：“模型抽出的事实是候选，不会自动生效，也不会注入偏好”。
- 实际 `src/aimem/scheduler.py:digest()`：`source_type NOT LIKE 'llm:%' OR COALESCE(confidence,0) >= 0.9` -> 高置信 LLM 候选会**自动 active**。OpenSpec delta spec 也明确要求这条（Option B）。

**修复建议**
1. 先确认产品决定：保留 `>=0.9` 自动晋级，还是回退为人工/阈值可配。若保留：
   - 更新 STATUS 的四道护栏表：改为“高置信（>=0.9）且原文引句校验通过的 LLM 事实会自动生效；偏好快照仍排除 `llm:*`；无人工审核”。
   - 更新 README “实体与关系”段：写明自动晋级条件、`confidence` 来源是模型自报、可用 `auto_promote_threshold`/配置收紧。
   - STATUS 的图谱段改为“插件已登记 `memory_graph`（evidence_only 只读）”；验证段改为本次 Windows 结果。
2. 若回退：同步改 `digest` 与 spec，并补回归。
3. 检查 `docs/STATUS.md` 里所有 `#Lxxx` 行号引用是否仍然指向正确函数（本次改动后已漂移）。

**验收**
- `grep -R "不会自动生效\|不会自动晋级" docs dsh-plugin/README.md` 不再出现与代码矛盾的说法。
- `openspec validate vnext-chat-memory-sync` 仍通过。
- 文档明确写出“自动晋级的事实会进入 `recall` 的 memory 段，但不会进入偏好快照”。

---

### E2E-05（P2）`MIN_SEMANTIC_SCORE=0.8` 偏高，证据级语义融合基本失效

**证据**
`src/aimem/retrieval.py`：`MIN_SEMANTIC_SCORE = 0.80`。用包内真实 bge-small-zh-v1.5-q8_0 实测（`.aimem-e2e/cos_probe.py`）：

| 文档 | 查询 | cosine |
|---|---|---|
| 我们把数据库迁移到新的 PostgreSQL 新集群 | 数据库搬迁的时间定了吗 | 0.574 |
| 用户偏好 先给结论再展开 | 回答顺序偏好 | 0.611 |
| Orion 项目计划在 2026-01-15 发布 | 哪天上线 | 0.427 |
| 以后请用中文回答，保持简洁 | 你希望我用什么语言回答 | 0.490 |

结果：`recall` 的 **memory** 段能靠 `vec_mems`（无阈值）命中，但 **evidence** 段（带出处原文）在语义命中时几乎永远被 0.8 过滤掉；E2E 里多次出现 `memory` 有、`evidence` 空。与“返回最多三条带出处原文”的产品承诺不符。

**修复建议**
- 把阈值做成配置（如 `embedding.min_semantic_score`，默认 0.55–0.62），并用上面 4 组数据做校准回归；同时保留 uppercase 硬锚点校验。
- 或在文档中明确“BGE 只增强 memory 召回，evidence 仅字面/FTS”，不再宣称语义出处。
- 注意降低阈值会引入假阳性，建议用固定样本集算 precision/recall 后再定值。

**验收**
- 新增单测：semantic 返回 0.6 时证据能进入结果；0.4 时不进。
- 真实 E2E：同义查询能同时返回 memory 和 evidence（excerpt 含原文）。

---

### E2E-06（P2）`memory_graph` 契约与真实图谱质量

**现象/根因**
- `src/aimem/graph.py:query()` 只有传 `node` 才建立 `seed`；`node=None` 时 `seed=set()` -> `if not hops: return {"nodes": [], "edges": []}`。但 MCP 工具签名 `memory_graph(node="", ...)` 把 node 做成可选，插件 instructions 也写“Call memory_graph(evidence_only=True) for multi-hop entity relations”，模型很容易不传 node 得到空结果。
- 真实 0.1.18 台账快照（247 active）里 371 个 graph_node、621 条边，节点名大量是 JSON 片段/代码行，例如：
  `"_comment": "..."`、`"justification": "Allow reading jira-kit's delete help..."`、`'$user\"...Write-Host...'`。这些是决策/关系抽取把原始 JSON/代码当实体名落库，不是实体。`_kg_hits()` 用 `name LIKE %term%` 命中它们后会把噪声边注入 `recall`。

**修复建议**
1. 契约二选一：
   - 把 `node` 设为必填（FastMCP 参数去掉默认值），description/instructions 明确“必须给实体名”；或
   - `node` 为空时返回“最近的 N 条带证据边”（按 updated_at/edge 数量），并在返回里带 `mode` 说明。
2. 图谱卫生：在 `relations.py` / `kg_extract.py` / `decision` 投影写 node 前做实体名合法性过滤（拒绝以 `{`/`"`/`$` 开头、含 `":`、含换行、长度异常、纯代码符号的候选），并加单测；对已有脏节点提供一次性清理/重建路径（`graph.rebuild` 已经是全量重建，确认规则修好后重建即可）。
3. `_kg_hits` 只接受 `kind` 在白名单内的节点（project/person/system/table/field/document），不要用任意 `graph_node`。

**验收**
- 单测：`memory_graph(node="")` 的行为与文档一致；脏名字不落库。
- 真实快照重建后：`select name from graph_node limit 20` 不再出现 JSON/代码片段；`recall("CAC UAT 日期")` 的 `graph_edges` 不含无关 `user` 边。

---

### E2E-07（P2）`document-panel.test.cjs` 的 jsdom 依赖兄弟目录

**现象**
`require.resolve('jsdom', {paths:[__dirname, '../../dsh-owner-lab-alpha3']})` 实际命中 `C:/.../memory/dsh-owner-lab-alpha3/node_modules/.pnpm/jsdom@29.1.1.../lib/api.js`；从 `aimem-vnext` 和 `aimem-vnext\dsh-plugin` 解析都是 `MODULE_NOT_FOUND`，仓库没有 `node_modules`，全局也没有 jsdom。干净 clone / CI 下该测试必失败。

**修复建议**
- 在 `dsh-plugin/package.json` 加 `devDependencies: {"jsdom": "^29.x"}`（或 root workspace），CI 里 `npm ci`/`pnpm install` 后再跑；测试里只从自身/根 `node_modules` 解析。
- 如果暂时不想引依赖：检测不到 jsdom 时 `test.skip('jsdom not installed')` 并打印安装命令，不要静默依赖外部目录。

**验收**
- 干净 clone + 安装依赖后 `node --test dsh-plugin/document-panel.test.cjs` 5/5。
- 未安装 jsdom 时显示明确 skip 而非 MODULE_NOT_FOUND。

---

### E2E-08（P2）启动被动同步的可靠性/费用风险

**现象/代码**
- `plugin_runtime.py` 的 `main()` 在 `server.run()` 前调用 `maybe_start_passive_sync(api.cfg)`；每个 DSH 会话都会起一个 MCP 进程，因此每个进程都会检查一次 24h 冷却。
- 冷却只认 `last_success_at`；若同步长期 `partial`（例如 BGE 起不来、某来源报错），`last_success_at` 不前进，**每次开会话都会重跑一次**（含 LLM 抽取，用户真配置 `llm.enabled=true` 时会产生费用）。
- 与显式 `sync_now` 抢 `sync_lock` 时直接返回 `{"status":"busy","outcome":"not_started"}`，没有 `retry_after_ms`，宿主/模型不会自动重试。本次实测两次抢锁都恰好成功，未复现，但代码路径成立。
- `AIMEM_PASSIVE_SYNC_INTERVAL_HOURS` 只控制成功后的冷却，不控制失败重试。

**修复建议**
- 回执增加 `last_attempt_at` / `last_error`，失败后至少冷却一个短周期（如 1h）再重试；或指数退避。
- `sync_now` busy 时返回 `retry_after_ms`（例如 2000–5000），并在工具描述里提示可重试一次。
- 启动被动同步加 5–30s 随机延迟，避开 MCP initialize 与用户首条消息；或仅在首次会话（无 receipt）时立即跑，其余交给 Regular。
- 文档明确“被动同步会执行 llm_extract（若开启），会产生模型调用费用”。

**验收**
- 单测：连续两次 `maybe_start_passive_sync`（第一次失败/partial）第二次在退避窗口内不触发。
- MCP E2E：`sync_now` 在被动同步持锁时返回带 `retry_after_ms`。
- 真实宿主：新会话首条消息不被同步阻塞（remember/recall 延迟 < 1s，不含 BGE 首次加载）。

---

### E2E-09（P3）vendor jieba 的 3 条 `SyntaxWarning`

**现象**
每次启动 MCP/CLI，stderr 出现：
```
vendor\jieba\__init__.py:44: SyntaxWarning: invalid escape sequence '\.'
vendor\jieba\__init__.py:46: SyntaxWarning: invalid escape sequence '\s'
vendor\jieba\finalseg\__init__.py:78: SyntaxWarning: invalid escape sequence '\.'
```
不影响功能，但污染 DSH MCP 日志，也会让“stderr 非空=失败”的验收脚本误判。

**修复建议**
- 构建期把 3 处正则改成 raw string（`r"..."`），或升级 vendor 的 jieba 版本；不要改用户全局 Python。
- 或在 `plugin_runtime.py` 最顶部 `import warnings; warnings.filterwarnings("ignore", category=SyntaxWarning, module="jieba")`（注意 SyntaxWarning 在编译期发出，filter 需在 import 前生效；构建期修更稳）。

**验收**
- 启动 MCP 后 stderr 为空（除真正的错误）。
- `python -W error::SyntaxWarning -c "import jieba"` 不报错。

---

### E2E-10（P2）打包链缺口与版本号不一致

**现象**
- `dsh-plugin/package.json` 与 `src/aimem/__init__.py` 都是 `0.1.13`，而 README 写 0.1.18，dist 里的 0.1.18 是 `build_documents_release.py` 硬编码 `VERSION="0.1.18"` 产出的。
- `dsh-plugin/build_release.py` 的 allowlist 只有 `package.json,index.js,client.cjs,plugin_runtime.py,sync_receipt.py,embedding_runtime.py,cordis.patch.yml,icon.svg,README.md`，**没有 `document-panel-host.js` 和 `client.document-panel.js`**；而 `index.js` 第 6 行 `import { createDocumentRunner, documentService } from './document-panel-host.js'`。用这个脚本从干净树构建出的包会在插件加载时直接 `ERR_MODULE_NOT_FOUND`。
- `build_release.py` 依赖 `dsh-plugin/build-assets`（未入库），干净 clone 无法构建。

**修复建议**
- `build_release.py` 的 files 增加 `document-panel-host.js`、`document-panel.cjs -> client.document-panel.js`、`locale`、`THIRD-PARTY.md`，并 assert 这些文件存在。
- 版本单一来源：从 `src/aimem/__init__.py` 读版本并写回 manifest（或反过来），去掉 `build_documents_release.py` 里的硬编码；发版时同步改 README/CHANGELOG。
- 增加“打包冒烟”步骤：解包 tgz -> 检查 `index.js` 的 import 都在 -> 安装到临时 DSH profile -> `list_tools` 含 10 个工具 -> 卸载。CI 可只做前两步。
- 明确 `build-assets` 的获取方式（下载脚本 + sha256），否则“可重复构建”不成立。

**验收**
- 在干净 clone 上按 README 一条命令构建出 tgz；解包后静态检查 `index.js` 的 import 目标存在。
- 安装到 `aimem-e2e` profile 后 MCP `list_tools` = 10，`remember` 可用。
- `package.json` 版本 = `__init__.py` 版本 = tgz 文件名 = README 版本。

---

## 4. 已验证“不是问题”的点（避免误修）

1. **tombstone 不复活**：`remember` 同内容在 retracted 后返回 `status=retracted`；本次未产生孤儿 evidence（同 hash 去重），但建议补一个“不同 hash 的 retract 后再 remember”的用例确认 evidence 不会绕过 `_visibility`。
2. **recall 的 evidence 在 BGE 失败时降级正常**：`ConnectionError` 被 `search_evidence` 捕获，字面/FTS 仍返回。
3. **删掉 `embed/bin/llama-server.exe` 后**：`_can_embed()` 为 false，recall 仍能用字面/FTS 工作（E2E 已验证）。
4. **24h 冷却**：同一 home 立即重启 MCP，不会重跑被动同步（`started_at` 不变）。
5. **偏好注入**：`prompt-preferences.json` 写完后，新会话系统提示确实包含“顺序：先给结论再展开”（宿主输出里模型自己引用了它）。
6. **readOnlyHint**：`recall/memory_graph/email_evidence_recall/status/email_search/email_read` 均为 true；`remember/sync_now/email_ingest` 未标注（应为写）。
7. **Outlook 授权边界**：`email_search(folder=".../Inbox")` 返回 `outside_grant`；revoke 后 `sync_now(include_outlook=true)` 返回 `not_configured` 且不读邮箱。
8. **真实台账兼容**：0.1.18 的 18MB DB 快照用 0.1.19 代码读取，247 条 active 正常，无迁移报错。

---

## 5. 修复后总验收清单（Stage 2 Gate）

- [x] E2E-01：remember -> 立即同义 recall 命中（宿主 + 单测 + MCP E2E）
- [x] E2E-02：recent_only 邮件 evidence.ts 为真实 UTC，且不晚于 finished_at
- [x] E2E-03：Windows `dsh-plugin` 7/7，失败用例也能清理
- [x] E2E-04：STATUS/README 与 `digest` 行为一致；`openspec validate` 通过
- [x] E2E-05：阈值有配置/校准结论（默认 0.55），语义证据能按预期返回
- [x] E2E-06：`memory_graph` 契约明确（`mode="recent"`）；实体名合法性过滤 + 白名单
- [x] E2E-07：干净 clone 下 panel 测试可跑或明确 skip
- [x] E2E-08：失败退避 + busy 带 retry 提示；LLM 费用写入文档
- [x] E2E-09：启动 stderr 无 jieba SyntaxWarning
- [x] E2E-10：干净构建可产出可加载的 tgz，版本三处一致（0.1.19）
- [x] 回归：21 定向 + 208 单测（3 skip）+ 7 插件 Python + Node 5 pass/1 skip + MCP E2E 36/36 + Outlook COM + 宿主 remember/recall
- [x] 真机 Desktop 点一次 `remember`，确认工具审批/交互符合预期

---

## 6. 附：本次验证环境与清理

- 验证包：`aimem-vnext/dist/aimem-memory-0.1.19-win-x64.tgz`（sha256 `3a50ede7...`，基线 stage 0.1.18 + vnext 源码叠加）
- 隔离 profile：`C:/Users/joeqiu/.dsh/profiles/aimem-e2e`（160MB，0.1.19 已装；不想要可整目录删除）
- 证据/脚本：`.aimem-e2e/`（18MB，保留日志与探针）
- 清理：测试建的 4 个 DSH 会话已删；Outlook 测试子文件夹已删（`residual=[]`）；真实 `~/.aimem` 未读写；真实 `~/.dsh/profiles/desktop` 未改。
