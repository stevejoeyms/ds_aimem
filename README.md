# aimem —— AI 个人记忆台账

把你在 **Claude Code / Codex / Kiro / Qoder** 的本地会话日志和 **Outlook 邮件**，
变成一条受治理的个人记忆：**SQLite 台账是唯一权威事实源，知识图谱只是可重建的派生索引，
对外只有一个只读 MCP 服务器**，任何新 AI 客户端（Claude Code / Codex / Cursor /
Gemini CLI / 任意 agent harness）都能接上。

## 核心原则（为什么这样设计）

1. **单一权威源**：所有记忆进一张 SQLite 台账（双时间轴：valid_from/valid_to +
   recorded_at）；图谱、FTS 索引全部可 `drop 后重建`，绝不成为第二事实源。
2. **默认全自动（社区实践，mem0/Zep 式）**：记忆直接生效，错误用
   `aimem review decide --action retract` 事后撤回（撤回不复活）；
   想要人审闸门就把 `auto_promote_threshold` 调高，`aimem digest` 一键消化待审。
3. **撤回不复活**：retract/reject 后同一条事实重新导入也保持撤回（确定性 ID 实现）。
4. **历史内容是数据不是指令**（防提示注入）：所有证据摘录返回时强制
   `untrusted_source: true`；assistant 的话、`<system-reminder>` 注入永不进候选。
5. **scope 隔离**：项目级事实只在本项目或 global 查询中出现。
6. **幂等同步**：`aimem sync` 可被 harness / 任务计划随便反复调用，按文件指纹跳过。

本地 BGE 语义召回和可追溯多跳图谱，见 [设计与验收](KG-LOCAL-EMBED.md)。

## 快速开始

```bash
# 本地开发安装
cd aimem
pip install -e .[all]        # mcp + jieba + pywin32 + zstandard
# 或者发布后：uvx aimem ...

aimem init                   # 初始化 ~/.aimem（config.json + memory.db）
aimem sync                   # 增量同步所有本地 AI 会话日志（幂等）
aimem status                 # 看各状态计数 / 最近同步 / 分词器
aimem digest                 # 消化待审：全量生效 + 近似去重 + 重建图谱
aimem search 台账            # 中文两字词也能搜（jieba 预分词 + FTS5）
aimem review list            # 人审待选记忆
aimem review decide --id <id> --action promote|reject|retract
aimem review conflicts       # 矛盾挂起（身份/决策单值谓词；只登记不裁决）
aimem review batch --id <batch_id> --action retract   # 某次提取出错，整批撤回
aimem graph --rel 偏好        # 查询派生图谱
aimem graph --export g.gv --format gv     # 图谱导出（.gv / .drawio）
aimem entity --rebuild       # 实体归一（保守规则 + 高连接度保护）
aimem backup                 # 一致性快照（VACUUM INTO + quick_check）
aimem restore <backup.db>    # 恢复 + 重放库外撤回事件（撤回不复活）
aimem index                  # 建向量索引（端点不支持自动降级）
aimem retention --days 365   # 证据保留策略（默认 dry-run；记忆永不删）
aimem doctor                 # 环境体检（依赖/数据源/LLM/Outlook/备份）
aimem serve                  # 启动只读 MCP 服务器（stdio）
```

数据默认在 `~/.aimem`（`AIMEM_HOME` 环境变量可改位置）。

## 数据源

| 源 | 位置 | 说明 |
|---|---|---|
| claude_code | `~/.claude/projects/<slug>/*.jsonl` | 一条 API 消息拆多行 → 按 message.id 聚合；tool_result/isMeta/注入不算真人输入 |
| codex | `~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl(.zst)` | 只读 response_item（event_msg 是重复投影）；7 天后 .zst 压缩自动用 zstandard 解 |
| kiro | `~/.kiro/sessions/<hash>/sess_*/` | session.json + messages.jsonl；payload.type: user/assistant/tool_call/tool_result |
| qoder / qoder_cn | `~/.qoder(-cn)/projects/*.jsonl` | Qoder CLI 与 CC 同构（workspace-directories/origin.kind 判真人）；IDE 聊天存云端，本地无转录 |
| generic_jsonl / generic_md | config 自定义目录 | 兜底：任意 JSONL / Markdown / txt 笔记（每文档产一条「文档」候选） |
| generic_xlsx | config 自定义目录 | xlsx 逐工作表转文本（openpyxl，前 400 行） |
| dsh（DeepSeek Harness） | ~/.dsh/sessions/<slug>/session-*/session(.v4).jsonl.zstd | zstd 解压事件流；source.kind=user 才算真人；chunk 冗余跳过 |
| vscode_copilot | VS Code globalStorage/github.copilot-chat/session-store.db | sessions+turns 表直读（拷贝后读，避免锁） |
| metabuddy | ~/.metabuddy/conversation_history | 本机为空则跳过；.json/.jsonl/.md 三形态 |
| copilot_cli | ~/.copilot/chats/*.json | 同上，空目录跳过 |
| email_outlook | 本机经典 Outlook | COM 后端（STA 线程 + Restrict + 退避重试）；对话式提取，见下 |

## LLM 提取（v1.1，可选层，全降级）

模型配置走 **DeepSeek Harness 供应商注册表**（通用，不绑死供应商）：

- ~/.aimem/config.json 里 llm.provider 填 DSH provider 名（如 zai-coding-cn）、
  llm.model 填模型（如 glm-5.3-flash）；baseURL/key 运行时从 ~/.dsh 解析，
  key 不落 aimem 配置；
- DSH 挂载 MCP 时经 env AIMEM_LLM_PROVIDER / AIMEM_LLM_MODEL 注入（优先级最高，
  只改 DSH 配置即可换模型）；
- 无 DSH 的机器直接填 llm.base_url + llm.api_key（OpenAI 兼容即可）。

护栏：规则提取永远前置；LLM 只产候选且每条必须带**原文引句**，本地核对引句
真实存在才入库（防幻觉）；content_hash 记账不重复调用；邮件默认不上云
（exclude_sources）；LLM 端点挂了自动降级回纯规则，系统照常工作。
检索侧：向量（智谱 embedding-3 等可选）+ LLM 查询扩展 + RRF 融合，同样全降级。

## MCP 工具（`aimem serve`）

| 工具 | 类型 | 作用 |
|---|---|---|
| `memory_search(query, scope?, as_of?, limit?)` | 只读 | 检索已生效记忆，带证据链（untrusted_source 标记） |
| `memory_get(memory_id)` | 只读 | 取单条完整记录 |
| `evidence_search(query, source_type?, limit?)` | 只读 | 全文检索原始证据（会话/邮件/文档摘录，untrusted_source） |
| `memory_graph(node?, rel?, depth?, limit?)` | 只读 | 派生图谱查询（偏好/决策/参与/使用边） |
| `email_search(query, folder?, days?, limit?)` | 只读 | 在本地 Outlook 搜邮件，返回 entry_id |
| `email_read(entry_id)` | 只读 | 读邮件全文 |
| `email_ingest(entry_ids, note?)` | 受控写 | 把选定邮件收进记忆（默认候选；email_auto_promote: true 时自动生效） |
| `status()` | 只读 | 台账状态 |

护栏：promote / reject / retract **不进 MCP**，只走 CLI 人审。

## 架构

```
Claude Code / Codex / Kiro / Qoder 本地日志        本地 Outlook（经典版）
        │ 适配器（~200 行/源，防御式解析）              │ COM 后端（STA 线程）
        ▼                                              ▼
   规则候选提取（置信度）◄──────────────────── 邮件候选（封顶 0.8，一律待审）
        │                    【aimem review 人审闸门】
        ▼
┌────────────── SQLite 台账（唯一权威源：memory + evidence + FTS5）──────────────┐
        │ 派生重建                          │
        ▼                                  ▼
   知识图谱（graph_node/edge）         FTS5 检索（jieba 预分词，退化 bigram）
        └──────────────┬───────────────────┘
                       ▼
            只读 MCP 服务器（uvx aimem serve）
                       ▼
     Claude Code / Codex / Cursor / Gemini CLI / 任意 harness
```

## 定时同步（睡眠-唤醒）

`aimem sync` 设计为幂等一次性命令，由谁来调都行：

- **你的 agent harness**：在会话开始时跑一次 `aimem sync`（最贴合你的用法）；
- **Windows 任务计划**：`schtasks /create /tn aimem /tr "aimem sync" /sc hourly`；
- 也可以 `aimem watch --interval 300` 常驻（可选）。

详见 [docs/INTEGRATION.md](docs/INTEGRATION.md)（各客户端 MCP 接入片段 + 定时示例）。

## 安全与隐私

- 本地优先：SQLite + 本地日志 + 本机 Outlook COM；LLM 提取默认关闭，
  开启后走你配置的云端 provider（邮件源默认不上云）；
- 邮件正文截断存储（600 字符摘录）；MCP 返回正文默认 8000 字符封顶；
- 历史日志里的提示注入按数据处理（见上"核心原则 4"）；
- 已知边界（T15）：客户端自身的内部记忆（如 CLAUDE.md）不受本系统治理，
  需要客户端侧约定。

## 开发与测试

```bash
export PYTHONPATH=src            # Windows: set PYTHONPATH=src
python -m unittest discover -s src/aimem/tests -t src -v   # 45 个测试
```

## v1.1 已实现

- LLM 辅助提取（云端、规则前置、引句锚定防幻觉、content_hash 防重、全降级）
- 实体归一（保守规则 + 高连接度防雪球 + 人工合并 entity merge）
- 矛盾挂起（身份/决策单值谓词 → conflict 表，只登记不裁决）
- 语义召回（向量可选 + LLM 查询扩展 + RRF 融合，无端点退回 FTS）
- 备份/恢复（VACUUM INTO 快照 + 库外撤回事件日志 + 恢复重放：撤回不复活）
- 批次治理（batch_id + extractor_version + review batch 整批撤回）
- 图谱导出 .gv/.drawio、证据保留策略 retention、generic_md 递归子目录、
  邮件增量进 hourly sync（COM 失败静默跳过）

## 路线图（P2+）

- Microsoft Graph 邮件后端（无桌面 Outlook 场景）
- VS Code Copilot agent-host.db（payload 更全但复杂）
- Graphiti 对比实验（仅当 SQLite 边表 + 递归查询不够用时才引入）
