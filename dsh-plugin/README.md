# aimem · DeepSeek Harness 本地个人记忆 0.1.19

拟验收环境：Windows x64、DeepSeek Harness Desktop 0.2.2-rc.5。单文件包带 MCP、SQLite 检索、图谱和本地 BGE，复用 Harness Python 3.12。包内不含个人数据库、邮件、历史或密钥。

## 导入与使用

1. **全新安装**：Harness → 插件 → 添加插件 → 安装第三方插件，填写 `aimem-memory-0.1.19-win-x64.tgz` 的绝对路径，不用解压。
2. **覆盖升级（避免 Windows 文件占用 `EPERM`）**：完全退出 DSH Desktop 后执行（或先在 UI 卸载旧版、重启 Desktop 后再装新包）：
   ```powershell
   dsh plugin --profile desktop remove @local/aimem-memory
   dsh plugin --profile desktop add '<绝对路径>\aimem-memory-0.1.19-win-x64.tgz'
   ```
3. 直接说「增量同步一次本地记忆，只报统计」；@aimem 仍是可选快捷入口，不是权限控制。同步不会创建定时任务。
4. `mcp__aimem_local__status` 可看最后一次尝试、最后成功、无变化、部分失败、向量与偏好快照状态。模型可用 `recall` 查本机台账原文；邮件只能点名读（`email_search` / `email_read` / `email_ingest`）。已有旧 MCP 不受这份配置控制。

本包提供 `remember` 与 `recall` 工具：明确表达偏好、要求或事实时可通过 `remember` 即时入库；普通对话里提到此前聊过、决定过、约定过的事或已消化入库的邮件时，由模型自行决定调用 `recall`（融合字面/FTS5、本地 BGE 向量、图谱邻域并按来源去重），返回最多三条带出处原文与已生效结论。**被引用的原文会进入当前对话、随会话保存，并跟着分享或导出一起走**，和把内容贴进聊天是同一种代价。未入库的 Outlook 邮件仍需本地选定文件夹后再同步或点名读取。是否调用取决于模型判断，不是硬性保证。升级不改写配置，也不删除本地台账。

本机 CLI 可按证据查询；同步回执的 `vector_index_ready` 仅表示本地索引刷新成功，不代表聊天授权。

### 实体与关系（0.1.19）

同步时可用你自己的模型从会话里抽实体与有向关系，落进派生图谱。本体是封闭的（项目、人、系统、表、字段、文档），关系也是封闭的（参与、负责、依赖、确认、改期、引用）；不做开放域抽取。每条实体和关系必须带逐字原句，原句在原文里找不到就整条丢弃；关系两端必须同时是本次抽到的实体。实体只做字面归一（大小写、空白、NFC）和显式别名，**不做相似度自动合并、不做后缀裁剪**（“客户A中心”不会并成“CAC”）。冲突并列保留，不裁决成唯一结论。抽取结果是派生数据：证据被删，边随之消失；图谱只重建不手改。

用哪个模型由你定：默认跟随 `~/.aimem/config.json` 的 `llm.provider` / `llm.model`，可从 DSH 供应商注册表解析 baseURL 和 key（key 只在内存里，不写进 aimem 配置）。单次换模型用 `sync_now(provider="…", model="…")`，结果按模型分别记账、并列保留。不想把会话发给模型，就把 `llm.enabled` 设为 false（默认关闭；插件尊重你的配置，不会自己打开）。注意：开启 `llm.enabled` 后，**被动每日同步也会执行 `llm_extract` / `kg_extract`，会产生模型调用费用**。抽取失败自动退回规则关系，不影响同步。

云端抽取默认不发送任何来源。只需在现有 `llm` 配置中加 `"allowed_sources": ["dsh"]`（例：只允许 DSH），并设 `"enabled": true`。允许项的粒度是采集源；请勿把混有不应外发内容的采集源加入。Outlook 与通用 xlsx 不允许走这条抽取路径。模型抽出的事实先以 `candidate` 写入，其中由模型自报置信度 `>= 0.9` 且原文引句校验通过的事实会在 `digest` 时**自动晋级为 `active`**（进入 `recall` 的 `memory` 段，但**不会**注入偏好快照），低置信候选保留为 `candidate`；可通过 `auto_promote_threshold` 或配置收紧，不要求人工审核。旧偏好快照会在新版本中失效，下一次同步重建。

图谱支持只读 `memory_graph(evidence_only=True)` 在聊天中按需查询，也可用于本地关系排查、核对原句和导出：例如 `aimem graph --node "报价系统" --rel "依赖" --depth 2 --evidence-only`。普通聊天的 `recall` 同时融合 1–2 跳图谱邻域与证据/台账检索。

### 偏好快照

同步会把台账里 `偏好` 谓词的事实归成三个字段——语言、详略、回答顺序——写进 `~/.aimem/prompt-preferences.json`。宿主每次组装会话前重读这个文件，所以新会话立即生效。快照里只有这三条短指令，不含原句；“这次用英文”这类临时指令不进台账，自然也不进快照。把 `preferences.enabled` 设为 false 后写空文本，不再注入。

## 本地文档证据

在聊天输入框键入 `/aimem`，点选 `/aimem-documents` 菜单项打开面板（不要当消息发送）。填 DSH Host 上的本机绝对路径。只预览单文件时可不填项目和证据库；保存、目录索引、项目检索和撤回需要项目以及已存在的专用证据目录。面板只响应已认证的本人连接，结果不写入聊天记录，也不发送给模型。源文件不上传。

### PowerShell 备用入口

用 DSH Host 上的 Harness Python 3.12 和插件目录里的 `plugin_runtime.py`。以下 `$python`、`$pluginRuntime` 填实际绝对路径；`$store` 指向自己创建的专用空目录，放在源目录之外，不使用共享网盘。

```powershell
& $python -I -S -B $pluginRuntime documents --help
& $python -I -S -B $pluginRuntime documents file $file
# 例如选取 Excel 的第 1 个工作表 A1:L20（工作表、行列编号均从 1 开始）
& $python -I -S -B $pluginRuntime documents file $xlsx --xlsx-window 1 1 1 20 12
& $python -I -S -B $pluginRuntime documents file $file --save --project '示例' --store $store
& $python -I -S -B $pluginRuntime documents directory $folder --project '示例' --store $store
& $python -I -S -B $pluginRuntime documents directory $folder --apply --project '示例' --store $store
& $python -I -S -B $pluginRuntime documents search 'UAT 日期是哪天？' --project '示例' --store $store
& $python -I -S -B $pluginRuntime documents retract $candidateId --project '示例' --store $store
```

仅在交互式终端输入 `yes` 后写入；预览不建库。目录只看当前层，先列新增、修改、删除；确认后索引新增或修改，未变跳过，失败可重试。旧摘录和被删除文件的摘录不会自动撤回。支持 UTF-8 文本/Markdown、Word 正文、文本 PDF（无 OCR）、受限大小的 XLSX（仅可见单元格，公式只读缓存）。返回最多三条摘录，带行、段落、页或单元格定位。索引只保存受限摘录，不是对整份文件的全文保证。

不改源文件，不上传，不调用模型，不做摘要或判断，不进主库或 Dreaming。存储是独立 SQLite，包含被确认的原文摘录和路径，不应共享该数据库。撤回影响后续检索，不会清除旧输出或备份。文件查证须显式打开面板。

## Outlook 与本地查询

本包支持从本机 PowerShell 运行本地配置命令（将两个路径替换为本机 Harness Python 和已安装插件文件的实际路径）：

```powershell
& $python -I -S -B $pluginRuntime outlook browse
& $python -I -S -B $pluginRuntime outlook browse --parent 'Account'
& $python -I -S -B $pluginRuntime outlook select --folder 'Account/Projects' --recent-only
& $python -I -S -B $pluginRuntime outlook revoke
```

选择前须有本地 aimem 配置。目录浏览只显示名称；选择会绑定 Outlook 的存储和文件夹身份，不读取邮件或启动同步。同名替换需重新选择；旧路径配置可重新选择来启用身份绑定。`outlook revoke` 清除插件授权、不删除已有证据，之后不能经 MCP 重新启用；同步忙时请稍后重试。这些本地命令不注册为 MCP 工具。

用 `outlook check` 检查授权配置；加 `--resolve` 时核对 Outlook 文件夹身份，不读邮件。加 `--progress` 时从已配置的 SQLite 只读查询对应回填断点；不加 `--resolve` 就不连接 Outlook。诊断不会改授权或断点。

### 点名访问与单次同步

插件默认注册三个邮件工具：`email_search`（在授权文件夹里搜，返回 entry_id）、`email_read`（读一封）、`email_ingest`（选定后入库待审）。它们只在 `plugin_outlook_enabled` 为 true 且已选定精确文件夹时工作；没有开关授权或未选目录时，不连接 Outlook。`configure_sources(outlook_access=true)` 只能开启已在本机选定的目录，不能新增目录；省略访问选项则保留现状。**只访问已授权的文件夹，不包含子文件夹，也不订阅文件夹。**要一次取多封，先 search 再 ingest。

**`sync_now()` 默认跳过 Outlook，即使已开通点名访问。** 只有本轮明确调用 `sync_now(include_outlook=true)`，且本机已有有效的精确目录授权，才同步 Outlook。此次选择不写回配置，也不影响下次调用；未授权时返回 `not_configured`，本轮不启动。同步只处理 MailItem；会议邀请等非邮件条目计为 `skipped_non_mail`。回执不返回目录路径。经典 Outlook COM 不适用于新版 Outlook。

**兼容边界：** 已有插件授权（`plugin_outlook_enabled=true` 加精确的 `plugin_outlook_folders`，或旧单目录 `plugin_outlook_folder`）继续允许点名访问，但不再让默认同步读取邮件。`configure_sources(outlook_sync=...)` 保留为 `outlook_access` 的兼容别名，只开关点名访问；读取响应请使用 `outlook_access`，`outlook_sync` 表示默认同步策略，固定为 `false`。传统 CLI 的 `email.sync_enabled` / `email.sync_folder` 不作为插件授权，也不会被插件同步改写；传统 CLI 与已有 Windows 任务行为不变。完整 CLI 安装可在本机运行：

- aimem evidence MQ --source-type email_outlook：显式查已入库邮件，有证据 ID 与原文定位。
- aimem decision show CAC UAT：读已投影事项及状态，不发送给模型。
- aimem decision retract-evidence <evidence_id>：撤销这条证据对决策的影响，重导不会重新产生该影响；不删除历史原文。

要分批回填，用本地 `outlook select --history-from` 或在 email 配置增加 `"plugin_outlook_history_from": "2026-01-01T00:00:00+08:00"`（示例，按授权范围调整）。每次显式启用 Outlook 同步后，最多完成每目录一个前向窗口，并独立补扫已扫描过的最近 72 小时；`folders_pending` 与 `recheck_folders_pending` 分别表示待续跑。未配置起点时只扫近期邮件，每目录最多 50 封，不能视为历史回填。

项目规则默认留空，示例与阶段验收见[项目状态](../docs/STATUS.md)及 [OpenSpec 变更](../openspec/changes/vnext-chat-memory-sync/proposal.md)。只识别明确格式和配置来源；旧 active 不是正式结论，不自动猜普通邮件里的结论。

## Regular（用户管理，不自动切换）

在验证你自己的隔离日程后，再选择 Regular 或现有 Windows 任务其中一个作为写入方。Regular 投递给模型，不保证工具执行。建议提示：

> 只调用一次 mcp__aimem_local__sync_now，传入 `include_outlook=false`，执行增量整理及已接入的消化（决策投影、图谱和向量刷新）；报告状态和计数，不读 Outlook 或返回原文，不创建或修改任务。

真正完成看同步回执及落库，不看模型回复。导入、卸载均不管理日程，也不删除本地数据库。
