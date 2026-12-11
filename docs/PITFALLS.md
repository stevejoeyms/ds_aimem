# 踩坑对照表：调研结论 → aimem 的工程决策

调研（2026-11-23，官方/第三方证据标注见源链接）汇总，每条都已在代码里落地或规避。

## MCP / 分发

| 坑 | 决策 |
|---|---|
| [官方 SDK v2 大版本破坏性变更](https://pypi.org/project/mcp/)，v1 线 3.10+ | 钉 `mcp>=1.28,<2`；FastMCP v1 用法 |
| stdio 服务 stdout 是 JSON-RPC 协议流，print 会腐蚀协议 | 日志一律 stderr；入口 `reconfigure(utf-8)` |
| Windows asyncio 子进程依赖 ProactorEventLoop，强改 Selector 策略会让 MCP 全挂 | serve 不改事件循环策略；COM 阻塞调用收敛 STA 线程，FastMCP 同步工具在线程池跑 |
| anyio 版本冲突 | 不手动钉/降 anyio，跟随 mcp 的约束 |

## FTS5 中文检索

| 坑 | 决策 |
|---|---|
| [trigram：少于 3 字的查询不命中](https://sqlite.org/fts5.html)（两字中文查不到） | 不用 trigram；**预分词 + unicode61** |
| unicode61 对 CJK 不切词、整句成 token | 写入与查询共用同一分词器 |
| jieba 是可选依赖（离线场景） | 双后端：jieba 可用则用，否则退化零依赖 bigram（两字中文仍可命中） |
| [外部内容表一致性是用户责任](https://sqlite.org/fts5.html#external_content_table_pitfalls)、contentless 删除坑 | 不用外部内容表：token 存自有 FTS 表，按 rowid 显式删/插，唯一写入路径在 ledger |
| 用户输入含 FTS 语法字符报错 | 每个 token 加引号；失败自动 LIKE 兜底 |

## Claude Code / Qoder 转录

| 坑 | 决策 |
|---|---|
| [一条 API 消息拆多行 JSONL](https://github.com/repowise-dev/skiplevel/blob/main/docs/schema-notes.md)，成本/内容统计虚增 | assistant 行按 `message.id` 聚合去重 |
| 大量噪音行类型（queue-operation / api-request* / file-history-* …） | 白名单只处理 user/assistant/summary(+Qoder workspace-directories) |
| isMeta / `<system-reminder>` / tool_result 都不是真人输入 | is_human 判定三重过滤；候选只来自真人 |
| 时间戳带 Z 后缀，Python fromisoformat 不认 | 归一化 Z → +00:00 |
| [Qoder CLI 转录与 CC 同构](https://github.com/vasihemanth/tokentelemetry/blob/main/docs/research/harness-survey/harness-qoder.md)（origin.kind=human/humanInput） | 共用解析器，Qoder 加两个分支 |
| [Qoder IDE 聊天存云端](https://github.com/vshulcz/deja-vu/blob/main/docs/registry/qoder.md)，state.vscdb 只剩 hidden/mode 标记（本机实测确认） | IDE 侧无本地转录可读；适配 CLI 目录，doctor 如实报告 |

## Codex 转录

| 坑 | 决策 |
|---|---|
| [event_msg 与 response_item 内容重复](https://github.com/repowise-dev/skiplevel/blob/main/docs/schema-notes-codex.md)，双计 | 只读 response_item |
| [7 天后压缩 .jsonl.zst](https://github.com/vshulcz/deja-vu/blob/main/docs/registry/codex.md) | zstandard 可用则解，缺库优雅跳过并在 files 表标注 |
| developer/system 角色 + `<user_instructions>` 开头是 harness 注入 | 跳过；role=user 且非注入才算真人 |
| function_call.arguments 是 JSON 字符串 | 原样存 excerpt，工具统计只记 name |

## Kiro（本机实测）

| 发现 | 决策 |
|---|---|
| `~/.kiro/sessions/<hash>/sess_*/`：session.json（workspacePaths/modelId）+ messages.jsonl | 适配器直读；scope 取 workspace basename |
| payload.type 全集：user/assistant/tool_call/tool_result/turn_*/session_metadata/usage_summary/agent_note | 只消费前四个；agent_note 是 `<session_context>` 注入，丢弃 |
| 本机 107 个会话、10384 条消息全解析无错 | 已入端到端验证 |

## Outlook COM

| 坑 | 决策 |
|---|---|
| [新版 Outlook(olk.exe) 不支持 COM](https://learn.microsoft.com/en-in/answers/questions/5951650/need-a-support-in-new-outlook-automation) | 文档明示仅经典版；doctor 检查 |
| [EnsureDispatch/gencache 缓存易损坏](https://support.pyxll.com/hc/en-gb/articles/360058200414) | 只用 Dispatch 动态代理 |
| MK_E_UNAVAILABLE（Outlook 没开）/ CO_E_SERVER_EXEC_FAILURE（权限级别不一致） | GetActiveObject → Dispatch 兜底；报错文案给出原因 |
| application busy（0x8001010A/0x80010105） | 指数退避重试 3 次 |
| [逐条 Find 慢，Restrict 走索引](https://learn.microsoft.com/office/vba/api/outlook.items.restrict) | 先时间窗 Restrict 再内存过滤 |
| COM 线程亲和（STA） | 专用 STA 线程 + CoInitialize；所有 COM 对象不跨线程 |
| 对象模型防护弹窗 | 不绕过（安全特性），文档引导放行 |
| Body 做过滤条件慢 | 只在 Python 侧做 contains 过滤 |

## 记忆治理（护栏用例）

| 风险 | 落地 |
|---|---|
| T08 撤回复活 | 确定性 ID + status 检查：retracted/rejected 不复活（有测试） |
| T02 scope 泄露 | SQL 级 scope 过滤：`scope=? OR scope='global'`（有测试） |
| T12 提示注入 | 证据全带 untrusted_source；assistant/注入不进候选（有测试） |
| T16 过度披露 | excerpt 600 字符截断、正文 max_body_chars 封顶、limit 上限 50 |
| T15 客户端内部记忆 | 明示为系统边界（README"安全与隐私"） |
| 重复导入 | 文件指纹跳过 + 确定性 ID 双保险（真实数据二轮 sync inserted=0 验证） |

## 复用判定

- [hstry](https://github.com/byteowlz/hstry)（Rust CLI，MIT）：不可作 Python 依赖；
  其数据源清单/路径表当索引参考 ✅
- [claude-code-types](https://www.npmjs.com/package/claude-code-types)：TS 类型字典，对照写 Python ✅
- Python 侧无现成"CC+Codex 全格式"解析库 → 自写（每源约 150-200 行，防御式）


## 新增四源（本轮实测）

| 发现 | 决策 |
|---|---|
| DSH session 头行字段在顶层（非 data 内），头行含 cwd/id/createdAt | 解析时先查顶层再查 data；scope 取 cwd basename |
| DSH chunk 类事件（assistant/chunk、text-chunks、tool-call-chunks）是流式冗余投影，与 assistant/message 重复 | 只消费 message/tool 事件，防双计 |
| DSH 同目录 session.jsonl.zstd 与 session.v4.jsonl.zstd 并存（迁移双写） | 取 v4 优先 |
| DSH user/message 的 source 是 dict（kind=user 才是真人，splice 是压缩回填） | is_human 双重校验（kind + < 前缀） |
| VS Code Copilot：session-store.db 含 sessions+turns（user_message/assistant_response 现成列），agent-host.db 更全但 payload 复杂 | v1 读 session-store.db（拷贝后读防锁）；agent-host 留 P2 |
| MetaBuddy conversation_history / kb / WebView 存储全空 | 适配器就位（json/jsonl/md 三形态），有数据即入库 |
| Copilot CLI ~/.copilot/chats 为空 | 同上 |
| Kiro CLI data.sqlite3 的 conversations_v2 表 0 行、cli jsonl 0 行 | 未用即无数据，不做盲适配 |

## 记忆策略演进（2026-11-23）

| 决策 | 依据 |
|---|---|
| 默认从「人审闸门」改为「全自动 + 事后撤回」 | 社区实践对齐：mem0 / Zep / letta 均自动入库、事后纠错；逐条人审在量级下不可持续（本机 91 条积压即为实证） |
| 新增 `aimem digest`（全量生效 + 近似去重 supersede + 重建图谱） | 自动化对应的人审替代物：去重用归一化前缀/包含判定（保守，宁缺勿滥） |
| 模型事实固定晋级 | `llm:*` 置信度 ≥0.9 在每次 sync 收尾自动生效；规则候选仍看配置文件里的 `auto_promote_threshold`，邮件 `email_auto_promote` 独立开关 |
