# aimem 实现状态

本文按仓库源码和回归测试核对，不以路线图、包版本或工具名称判断能力是否上线。**已实现**指有可执行路径；**试点**指已有实现但范围有限，或只在隔离环境验证；**未完成**指缺少相应实现或上线验收。本文不代表生产部署验收。

## 四道护栏

| 护栏 | 状态与边界 | 源码与验证入口 |
| --- | --- | --- |
| LLM 高置信事实自动生效，低置信进候选，且均不注入偏好 | **已实现。** 先核对原文引句，再以 `candidate` 写入；每次 `sync` 收尾把满足 `COALESCE(confidence, 0) >= 0.9` 的 `llm:*` 候选自动晋级为 `active`（进入 `recall` 的 `memory` 段，无人工审核门槛）；低置信保持 `candidate`。偏好快照只选规则可识别的已生效偏好，即使是已生效的 LLM 偏好也会排除。规则提取的自动晋级仍按配置文件里的 `auto_promote_threshold`（默认 0，面板与 MCP 不再写该键）；模型关系边是另一条派生路径，不属于事实晋级。 | [候选写入](../src/aimem/llm_extract.py#L68-L113)、[晋级筛选](../src/aimem/scheduler.py)、[偏好筛选回归](../src/aimem/tests/test_preferences.py#L50-L60) |
| 云端抽取只发送获准来源 | **已实现。** 定时同步中的事实与实体／关系抽取共享出站检查：默认关闭且白名单为空；即使配置放行，Outlook 和 XLSX 也会被硬拒绝。此约束针对抽取，不等于所有模型调用都在本地，也不约束宿主如何将聊天工具结果发给模型。 | [默认配置](../src/aimem/config.py#L63-L78)、[共享策略](../src/aimem/extraction_policy.py#L1-L15)、[双抽取器回归](../src/aimem/tests/test_kg_extract.py#L124-L153) |
| Outlook 当轮同步与长期访问授权分离 | **插件同步入口已实现。** 本地先选定精确文件夹并启用访问；普通 `sync_now`（含用户安排的 Regular）默认不读邮箱，只有本轮显式传 `include_outlook=true` 且持锁后复查仍有授权，才同步。MCP 配置不能新增授权文件夹。按需邮件工具和旧 CLI 同步是独立入口；这个布尔参数不是宿主认证凭证。 | [授权及同步入口](../dsh-plugin/plugin_runtime.py#L57-L111)、[本地授权回归](../src/aimem/tests/test_outlook_setup.py)、[归档验证脚本](../dsh-plugin/e2e_release.py#L317-L364) |
| 恢复旧备份后重放撤回 | **已实现，有前提。** 台账用确定性 ID 防止同一记录重导复活；恢复默认重放同一台账保留的库外日志，包含普通记忆撤回／拒绝和按证据撤回的决策、实验偏好。必须保留旁车日志且不禁用重放：只有数据库快照无法恢复之后发生的撤回；普通记忆事件若在快照中找不到对应记录会跳过。撤回不是清除已导出或已发给模型的副本。 | [重导检查](../src/aimem/ledger.py#L60-L90)、[恢复与重放](../src/aimem/backup.py#L152-L215)、[普通记忆](../src/aimem/tests/test_v11.py#L67-L90)、[决策](../src/aimem/tests/test_decision_restore.py#L16-L41)、[实验偏好](../src/aimem/tests/test_dreaming.py#L126-L146) |

## 图谱：有证据的派生索引，不是事实库

- **已实现：** 图节点和边保存在同一个 SQLite 中，由台账、工具使用统计、原文规则和模型抽取结果派生。带证据的边可以回链，统计边不等于原文证据。CLI、独立 MCP 与 DSH 插件均已登记 `memory_graph`（插件侧为 `evidence_only` 只读）。多跳是浏览关系，不是推导新事实。见[建图](../src/aimem/graph.py#L48-L93)、[查询](../src/aimem/graph.py#L105-L213)、[独立 MCP](../src/aimem/mcp_server.py)、[插件登记](../dsh-plugin/plugin_runtime.py) 。
- **试点：** 本地业务规则只覆盖特定表达，例如明确的 PRD 模板版本请求、有限的 SQL 表和匹配字段请求，不推断最终采用、执行记录或数据血缘。可选的 LLM 小本体已接入同步：关系类型有限，要求原文中出现引句及两端实体，图上只保留仍有证据的边。引用校验不证明模型正确理解了关系；不视为通用业务图谱。见[规则](../src/aimem/relations.py)、[模型校验](../src/aimem/kg_extract.py#L101-L173)、[图谱回归](../src/aimem/tests/test_graph_paths.py)、[小本体回归](../src/aimem/tests/test_kg_extract.py)。
- **未完成：图表自身的增量更新。** 同步可以增量抽取原文关系，但 `graph.rebuild` 仍在事务里删除并重建整张节点表和边表。恢复、手动重建及 `digest` 可直接重算规则关系，不等于增量路径。见[同步接线](../src/aimem/scheduler.py#L537-L550)、[全量重建](../src/aimem/graph.py#L48-L55)、[消化入口](../src/aimem/scheduler.py#L686-L687)。

## 增量做到哪一层

| 环节 | 当前行为 | 尚不支持或不能据此推断 |
| --- | --- | --- |
| 会话导入 | **已实现。** 大小、修改时间未变且上次成功的文件跳过；变动文件仍须解析，再用消息前缀摘要定位追加段，只处理新增消息。前缀改写、缩短或显式全量回放会重处理，处理失败清除游标，下次重试。证据和事实有稳定键。见[同步循环](../src/aimem/scheduler.py#L445-L519)、[游标回归](../src/aimem/tests/test_msg_cursor.py#L111-L155)。 | 不是按字节从文件末尾续读，不是实时监听；改写回放不等于自动撤回旧内容。 |
| 本地消化 | **已实现。** 决策按受影响事项重算；原文关系按证据与规则版本分批投影，每轮最多 2,000 条，不命中也记账，积压记为部分完成。插件有写锁、同步回执和本地向量索引步骤。见[决策投影](../src/aimem/decisions.py#L150-L186)、[原文关系投影](../src/aimem/relation_projection.py#L6-L52)、[插件回执](../dsh-plugin/plugin_runtime.py#L95-L164)。 | 不代表整条链路都增量：图仍全量重建，积压或索引失败时不能把入库成功当成本轮完整成功。 |
| Outlook | **已实现有界同步。** 配置回填起点后用逐文件夹的时间窗和 SQLite 断点推进，失败或截断不跳过未完成窗口；另有近期补扫。未配置起点时只扫近期，不代表全历史覆盖。见[扫描入口](../src/aimem/scheduler.py#L174-L275)、[进度游标](../src/aimem/email/progress.py)、[进度回归](../src/aimem/tests/test_outlook_progress.py)。 | 不承诺捕获补扫范围之外的迟到旧邮件；本轮未验真实邮箱或生产调度。 |
| 本地文档 | **试点。** 按需单文件摘录与目录预览／应用；目录按内容哈希识别新增、变更、未变和移除，成功处理才记录版本。见[目录实现](../src/aimem/document_directory.py#L110-L177)、[目录回归](../src/aimem/tests/test_document_directory.py)。 | 不是后台监听或默认聊天语义召回；目录移除记录不等于撤回既有项目记忆。 |

## 上线边界与验证

- **本人私聊隔离仍未验收。** 插件源码已登记通用 `recall` 与按需邮件工具，并可注入偏好快照；这些接线不等于逐轮本人认证和出站受众隔离。受保护的原文与助手派生回答仍需宿主共同防止被定时、共享、委派或恢复入口重放。不要把维护接口、研究接线或提示词约定当作该权限保证。见[插件工具](../dsh-plugin/plugin_runtime.py#L284-L346)、[提示上下文](../dsh-plugin/index.js#L64-L79)、[本人私聊参考层](../src/aimem/owner_chat.py)。
- **本次验证：** Windows x64 + Harness Python 3.12.14 实测：`test_ledger + test_v11` 20 项通过、`src/aimem/tests` 205 项通过（3 项跳过）、`dsh-plugin` Python 5 项通过、Node 10 项通过、MCP stdio E2E 36 项通过、Outlook COM 8 项通过，DSH headless 真实宿主 `remember`/`recall` 验证通过。
