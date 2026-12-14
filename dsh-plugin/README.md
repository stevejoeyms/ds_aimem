# aimem · DeepSeek Harness 本地个人记忆 0.1.34

以下为 Windows 候选包的安装说明，实机验收见仓库 E2E.md。

拟验收环境：Windows x64、DeepSeek Harness Desktop 0.3.0-rc.1。单文件包带 MCP、SQLite 检索、图谱和本地 BGE，复用 Harness Python 3.12。包内不含个人数据库、邮件、历史或密钥。

本地 BGE 运行时已随包提供（`embed/bin/llama-server.exe` + `embed/bge-small-zh-v1.5-q8_0.gguf`，512 维、CLS pooling）。向量化时插件仅在本机回环地址临时启动服务，结束后退出；不需要另外下载模型、安装 Python 包或联网。插件 `status` 的 `bundled_bge` 应为 `true`，同步回执的 `vector_index_ready` 应为 `true`。

## 左侧「本地记忆」面板

安装后在左侧栏点「本地记忆」，主区打开面板：

- **状态区**：结论记忆、候选、证据、向量覆盖、邮件授权、上次同步、待裁决冲突。只读，不触发同步。
- **LLM 消化区**：模型下拉，选项来自 DSH 的模型目录（`ctx.llm.listProviders()` + `listModels()`），首项是「跟随 DSH 当前模型」；启用开关和模型选择不会更改外发授权。保存后只写本机 `config.json` 的消化偏好和可选的 `provider/model` pin；这里没有 Base URL 或密钥输入。
- **设置记忆**。打开预填的新对话，按 Enter 后开始。先选 DSH 或其他检测到的助手，再分别决定本次是否总结历史、今后是否自动总结新增对话。确认后才保存。只用本地规则和检索也可以。
- **立即同步**。平时空闲时会自动同步，需要马上查找时可以手动触发。两种方式共用新增策略，默认都不读邮件。
- **可选邮件**。选 Outlook 后可沿用授权或在本机重新选择文件夹，再确认时间范围，近 90 天、近 365 天、自定义或从确认的最早时间起回填。可去掉默认排除项，或指定发件人全名、邮箱地址和主题关键词。默认按主题和发件人识别验证码、营销、系统提醒、Jira / Confluence 流程与订阅、审批提醒和自动报表。自动分类可能误判，人工回复和评论优先保留，明确指定的排除规则优先级最高。范围修改不删除已入库邮件。显式点名读取单封邮件仍受本机授权约束。

历史总结只在本次运行。模型未启用、来源未授权或桥不可用时只做本地处理，恢复后不会自动补发已处理内容。若中途退出，重新进入设置并明确选择历史总结可重试。相同来源已处理的相同文本不重复作为新增发送。模型调用按消息分批，单条过长时仍受模型输入长度限制。旧用户在重新设置前沿用原策略。

`/aimem` 斜杠文档面板已在 0.1.23 移除；需要看某个文件时，直接在对话里描述路径和要查的内容，模型会按需调用本地文档工具。`@aimem` 仍保留，作为显式召回入口。

## 导入与使用

1. **全新安装**：Harness → 插件 → 添加插件 → 安装第三方插件，填写 `aimem-memory-0.1.34-win-x64.tgz` 的绝对路径，不用解压。
2. **覆盖升级（避免 Windows 文件占用 `EPERM`）**：完全退出 DSH Desktop 后执行（或先在 UI 卸载旧版、重启 Desktop 后再装新包）：

   ```powershell
   dsh plugin --profile desktop remove @local/aimem-memory
   dsh plugin --profile desktop add '<绝对路径>\aimem-memory-0.1.34-win-x64.tgz'
   ```

3. 打开左侧「本地记忆」面板；先看状态，再决定「设置记忆」或「立即同步」。
4. 直接说「增量同步一次本地记忆，只报统计」也可以；`@aimem` 是可选快捷入口，不是权限控制。同步不会自动创建定时任务。
5. `mcp__aimem_local__status` 可看最后一次尝试、最后成功、无变化、部分失败、向量与偏好快照状态。模型可用 `recall` 查本机台账原文；邮件只能点名读（`email_search` / `email_read` / `email_ingest`）。已有旧 MCP 不受这份配置控制。

本包提供 `remember` 与 `recall` 工具：明确表达偏好、要求或事实时可通过 `remember` 即时入库；普通对话里提到此前聊过、决定过、约定过的事或已消化入库的邮件时，由模型自行决定调用 `recall`（融合字面/FTS5、本地 BGE 向量、图谱邻域并按来源去重），返回最多三条带出处原文与已生效结论。**被引用的原文会进入当前对话、随会话保存，并跟着分享或导出一起走**，和把内容贴进聊天是同一种代价。未入库的 Outlook 邮件仍需本地选定文件夹后再同步或点名读取。是否调用取决于模型判断，不是硬性保证。升级不改写配置，也不删除本地台账。

## 本机文档（按需，无面板）

0.1.23 不再提供 `/aimem-documents` 输入源和文档面板。需要预览、索引或检索本机文档时，在对话里说清路径和目的，让模型调用工具；也可以直接用命令行：

```powershell
& $python -I -S -B $pluginRuntime documents --help
& $python -I -S -B $pluginRuntime documents file $file
& $python -I -S -B $pluginRuntime documents file $xlsx --xlsx-window 1 1 1 20 12
& $python -I -S -B $pluginRuntime documents file $file --save --project '示例' --store $store
& $python -I -S -B $pluginRuntime documents directory $folder --project '示例' --store $store
& $python -I -S -B $pluginRuntime documents search 'UAT 日期是哪天？' --project '示例' --store $store
& $python -I -S -B $pluginRuntime documents retract $candidateId --project '示例' --store $store
```

仅在交互式终端输入 `yes` 后写入；预览不建库。目录只看当前层，先列新增、修改、删除；确认后索引新增或修改，未变跳过，失败可重试。旧摘录和被删除文件的摘录不会自动撤回。支持 UTF-8 文本/Markdown、Word 正文、文本 PDF（无 OCR）、受限大小的 XLSX（仅可见单元格，公式只读缓存）。返回最多三条摘录，带行、段落、页或单元格定位。索引只保存受限摘录，不是对整份文件的全文保证。

不改源文件，不上传，不调用模型，不做摘要或判断，不进主库或 Dreaming。存储是独立 SQLite，包含被确认的原文摘录和路径，不应共享该数据库。撤回影响后续检索，不会清除旧输出或备份。

## 实体与关系

同步时可用你自己的模型从会话里抽实体与有向关系，落进派生图谱。本体是封闭的（项目、人、系统、表、字段、文档），关系也是封闭的（参与、负责、依赖、确认、改期、引用）；不做开放域抽取。每条实体和关系必须带逐字原句，原句在原文里找不到就整条丢弃；关系两端必须同时是本次抽到的实体。实体只做字面归一（大小写、空白、NFC）和显式别名，**不做相似度自动合并、不做后缀裁剪**（“华东客户中心”不会并成“华东”）。冲突并列保留，不裁决成唯一结论。抽取结果是派生数据：证据被删，边随之消失；图谱只重建不手改。

模型来自 DSH 的模型目录，不由 aimem 维护凭据：面板里可以选「跟随 DSH 当前模型」（默认，DSH 换模型下一次消化就生效），也可以固定目录里的任意 `provider/model`。调用由宿主 `ctx.llm` 执行；aimem 只保存路由名，不保存 Base URL 或 API Key。每次抽到的结论按实际 `provider/model` 记账，换模型就是新一批，旧批次并存。不想把会话发给模型，就把 `llm.enabled` 设为 false（默认关闭；插件尊重你的配置，不会自己打开）。注意：启用模型、授权来源并选择自动总结后，**被动同步也会执行 `llm_extract` / `kg_extract`，会产生模型调用费用**。抽取失败自动退回规则关系，不影响同步。

云端抽取默认不发送任何来源。请在独立对话明确指定允许外发的来源，例如「启用记忆总结，仅允许发送 DSH 会话，保留当前模型」；允许项的粒度是采集源，请勿把混有不应外发内容的采集源加入。Outlook 与通用 xlsx 不允许走这条抽取路径。模型抽出的事实先以 `candidate` 写入，其中由模型自报置信度 `>= 0.9` 且原文引句校验通过的事实会在**每次 `sync` 收尾自动晋级为 `active`**（进入 `recall` 的 `memory` 段，但**不会**注入偏好快照），低置信候选保留为 `candidate`。这里不要求人工审核，也没有面板开关；`config.json` 里的 `auto_promote_threshold` 只影响规则候选，默认 0。旧偏好快照会在新版本中失效，下一次同步重建。

图谱支持只读 `memory_graph(evidence_only=True)` 在聊天中按需查询，也可用于本地关系排查、核对原句和导出：例如 `aimem graph --node "报价系统" --rel "依赖" --depth 2 --evidence-only`。普通聊天的 `recall` 同时融合 1–2 跳图谱邻域与证据/台账检索。

## 偏好快照

同步会把台账里 `偏好` 谓词的事实归成三个字段——语言、详略、回答顺序——写进 `~/.aimem/prompt-preferences.json`。宿主每次组装会话前重读这个文件，所以新会话立即生效。快照里只有这三条短指令，不含原句；“这次用英文”这类临时指令不进台账，自然也不进快照。把 `preferences.enabled` 设为 false 后写空文本，不再注入。

## Outlook 与本地查询

在「设置记忆」选 Outlook，可沿用授权、重新选择或先跳过。使用 Windows 经典 Outlook 时，选择 1、3、5 个或自定义数量（1–20 个）。每个经典 Outlook 弹窗只选一个目录。选完后统一核对列表并确认。父目录不会自动包含子目录。确认后替换原授权，取消则保留原设置。若打不开，可以回复「跳过邮件，继续设置对话」。

确认后，本次邮件初始化按固定时间范围自动分批完成，无需每轮回复。保持 DSH 和经典 Outlook 可用，退出后下次启动插件时从已完成的窗口继续。面板显示进度和结果，可暂停、继续或取消。暂停或取消在当前扫描窗口结束后生效，已入库的邮件会保留。若连续无进展，请检查 Outlook 连接后点「继续」。目录或授权变化时请重新设置。初始化完成后不会自动收取新邮件。

高级用法可从本机 PowerShell 运行本地配置命令（将两个路径替换为本机 Harness Python 和已安装插件文件的实际路径）：

```powershell
& $python -I -S -B $pluginRuntime outlook browse
& $python -I -S -B $pluginRuntime outlook browse --parent 'Account'
& $python -I -S -B $pluginRuntime outlook select --folder 'Account/Projects' --recent-only
& $python -I -S -B $pluginRuntime outlook revoke
```

选择前须有本地 aimem 配置。目录浏览只显示名称；选择会绑定 Outlook 的存储和文件夹身份，不读取邮件或启动同步。同名替换需重新选择；旧路径配置可重新选择来启用身份绑定。`outlook revoke` 清除插件授权、不删除已有证据，重新授权须本人再次选择确认；同步忙时请稍后重试。这些本地命令不注册为 MCP 工具。

用 `outlook check` 检查授权配置；加 `--resolve` 时核对 Outlook 文件夹身份，不读邮件。加 `--progress` 时从已配置的 SQLite 只读查询对应回填断点；不加 `--resolve` 就不连接 Outlook。诊断不会改授权或断点。

### 点名访问与单次同步

插件默认注册三个邮件工具：`email_search`（在授权文件夹里搜，返回 entry_id）、`email_read`（读一封）、`email_ingest`（选定后入库待审）。它们只在 `plugin_outlook_enabled` 为 true 且已选定精确文件夹时工作；没有开关授权或未选目录时，不连接 Outlook。`configure_sources(outlook_access=true)` 只能开启已在本机选定的目录，不能新增目录；省略访问选项则保留现状。**只访问已授权的文件夹，不包含子文件夹，也不订阅文件夹。**要一次取多封，先 search 再 ingest。

**`sync_now()` 默认跳过 Outlook，即使已开通点名访问。** 只有本轮明确调用 `sync_now(include_outlook=true)`，且本机已有有效的精确目录授权，才同步 Outlook。此次选择不写回配置，也不影响下次调用；未授权时跳过邮件并继续同步其他来源。同步只处理 MailItem；会议邀请等非邮件条目计为 `skipped_non_mail`。回执不返回目录路径。经典 Outlook COM 不适用于新版 Outlook。

**兼容边界：** 已有插件授权（`plugin_outlook_enabled=true` 加精确的 `plugin_outlook_folders`，或旧单目录 `plugin_outlook_folder`）继续允许点名访问，但不再让默认同步读取邮件。`configure_sources(outlook_sync=...)` 保留为 `outlook_access` 的兼容别名，只开关点名访问；读取响应请使用 `outlook_access`，`outlook_sync` 表示默认同步策略，固定为 `false`。传统 CLI 的 `email.sync_enabled` / `email.sync_folder` 不作为插件授权，也不会被插件同步改写；传统 CLI 与已有 Windows 任务行为不变。完整 CLI 安装可在本机运行：

- aimem evidence MQ --source-type email_outlook：显式查已入库邮件，有证据 ID 与原文定位。
- aimem decision show CAC UAT：读已投影事项及状态，不发送给模型。
- aimem decision retract-evidence <evidence_id>：撤销这条证据对决策的影响，重导不会重新产生该影响；不删除历史原文。

按回执的 windows_done、windows_total 和 remaining_days 查看邮件回填进度。窗口数仅代表当前批次。初始化进度请看「邮件初始化」，手动同步仍只执行一轮。

## Regular 与定时任务

设置记忆不创建日程。已有任务可继续使用，只有明确要求同步邮件时才传 `sync_now(include_outlook=true)`。自动同步对话无需额外创建任务。

真正完成看同步回执及落库，不看模型回复。导入、卸载均不管理日程，也不删除本地数据库。
## 0.1.27 升级与验证

- 先停止旧版 MCP，备份整个个人目录。首次打开旧版 v4 文件库会在同目录创建 SQLite 快照 `memory.db.pre-v5`，追加质量分列及裁决表。快照可能含旧凭据，按原库敏感级别保管。降级时先停服务，保留现有库和 WAL，恢复升级前完整备份。不要用旧进程打开新库。
- 新写入的 memory.value、note、evidence.excerpt 及其全文索引会遮盖可识别的长密钥赋值、常见裸密钥和完整 PEM 私钥。规则无法识别全部格式，不会清洗旧库、原始日志、附件或其他派生数据。曾泄露的密钥应轮换。
- 保留默认 0.9 规则。配置文件增加 `"quality":{"enabled":true}` 可选择 q1。只对模型候选按置信度、谓词、证据、重复和来源评分，默认 0.68 起晋级、0.50 以下否决、中间待审 30 天，到期在启用 q1 的同步中撤回。待审不会作为 active 结论召回。review_decision 保存最近裁决。可调用 `promote_policy.decide(conn, cfg, dry_run=True)` 预览。
- 仅在明确确认邮件初始化或手动指定邮件同步时回填。通过本机 select 绑定身份和历史起点，默认每文件夹 40 窗，每窗最多 33 天，每轮在窗口间检查 240 秒和 3 次错误预算。截断会缩窗，单封失败保留窗口待重试，持续失败需排查。无身份绑定的旧 history_from 配置保留旧路径。高级配置 email.history 支持 recent_days（days）、absolute 或 all（from）、interval（from 和 to，左闭右开），时间须有时区且分钟对齐。email.folder_plans 可按授权路径覆盖。重新选择或撤销授权会清除自定义历史范围。
- 面板保留最近一次邮件回执。stale_runtime 为真时请重启插件或 DSH。仅更换 Python 文件不会触发自动重启。
- 仓库已带 build-assets/local-embed/models 下的 BGE 权重及 licenses/LICENSE-BGE.txt。Windows 构建仍需补齐 build-assets 的 site-packages、local-embed/bin、其他 licenses 文件（含 PROVENANCE.md）和 requirements-win-amd64-py312.lock。使用 MCP 1.28 至 1.x，执行 `python dsh-plugin/build_release.py`。解包后将 AIMEM_PACKAGED_ROOT 指到 package，AIMEM_TEST_PYTHON 指到 Harness Python 3.12，再从 dsh-plugin 执行 `node --test` 覆盖真实 admin 子进程。


### 本地 embedding 模型来源

权重取自 DSH Portable 1.0.6 中的 AIMEM 0.1.26，与该包 PROVENANCE.md 的 SHA-256 一致。
[BAAI/bge-small-zh-v1.5](https://huggingface.co/BAAI/bge-small-zh-v1.5) · [CompendiumLabs GGUF 转换版本](https://huggingface.co/CompendiumLabs/bge-small-zh-v1.5-gguf/tree/5bf683e6a1bd454bbb60ba051088c50731d63fcb) · [MIT 许可](build-assets/licenses/LICENSE-BGE.txt)

`bge-small-zh-v1.5-q8_0.gguf`（26,472,640 字节）SHA-256 为 `5a88d266870fbd27c6f329df60de80e2d4cf3bbd5e6f080bd5c1b2e5abb12039`。
