# aimem 0.1.3：证据图谱与本地语义召回

## 设计约束

- 台账决定记忆是否生效；向量只找近义候选；图谱回答“什么和什么以何种关系相连，原文在哪”。语义相似不等于实体相同，遍历也不是传递推理。
- 图谱保留三类边：台账断言、来自用户原文的关系陈述、工具统计。后两类不写回台账。多跳默认排除无证据边；user 可作为起点或终点，不默认作桥。查询返回方向、路径、出处和有界预算状态。路径不表示所有边在同一时间同时有效；当前版无图谱历史时点推理。
- 类型化别名是显式可撤销的 SQLite 映射，不传递、不用向量自动合并。采用 NFC、大小写和空白规范化供同类型实体匹配，保留有意义标点。相同标签仍可能歧义；发现多个起点时按 seed_ids 区分，必要时用节点 ID。
- 图谱现在用保守规则抽取明确的组件清单与少量技术关系。原文问题、引用和方案不是事实。当前不做通用开放域关系抽取；拓展时先用明确关系/域和标注样本验误边，再考虑让 LLM 产候选、人工确认，不让模型直接写事实。

参考：[Graphiti 论文](https://arxiv.org/html/2501.13956v1)（原始 episode 与时态溯源）、[Microsoft GraphRAG Local Search](https://microsoft.github.io/graphrag/query/local_search/)（由节点返回原始文本）、[W3C PROV-O](https://www.w3.org/TR/prov-o/)（区分生成、引用和派生）、[SQLite FTS5](https://sqlite.org/fts5.html)、[BGE 模型卡](https://huggingface.co/BAAI/bge-small-zh-v1.5)。未移植外部框架、社区摘要或图数据库。

## 操作

若 8951 未在监听，另开 PowerShell 运行 `powershell -File "$HOME/.local-embed/start-embed.ps1"`；检查 `http://127.0.0.1:8951/health`。没有新增开机任务。现有的 `sync --digest` CLI 自动在台账处理后补齐当前模型向量；服务不可用时保留旧索引，查询退到 FTS。更换模型权重或池化方案必须换模型标识，避免复用同名向量。仅当前 active 台账走向量；会话原文仍用证据 FTS 和图谱链接；已有的 LLM 提取配置不因这项改动而改变。

```powershell
aimem index
aimem graph --rebuild
aimem graph --node .local-embed --depth 2 --evidence-only --json
aimem entity --alias tool "SQLite CLI" sqlite3
aimem entity --unalias tool "SQLite CLI"
```

本机设置：embedding.provider=local-bge，base_url=http://127.0.0.1:8951/v1，model=bge-small-zh-v1.5-q8_0.gguf，allow_remote_query_expansion=false。重连已在运行的 MCP 以加载新代码和设置；无需重启 llama-server。

## 本机验收（2026-11-24）

- SQLite quick_check=ok，foreign_key_check 无异常。图谱 314 节点、519 条断言/统计边，其中 5 条是这次规则从一条归档消息提取的关系；不要把总边数增长当成新知识增长。
- 从 .local-embed 出发两条真实两跳路径：到 512 维（经 BGE GGUF），和到 llama.cpp（经 llama-server.exe）。5/5 条边返回原消息定位；新启动的 MCP stdio 实测也返回 5 边、2 路径。
- 210 条 active 首建 210 个 512 维向量，约 3.1 秒；立即重跑 new=0。用不可达的本地地址模拟端点中断（未停止现有服务），结果和 FTS 基线完全一致。
- 单条非关键词查询测试了向量分支生效与延时，不等于相关性或 ROI。未来用固定人工标注查询集对比 FTS/向量/融合的 Recall@k、MRR、p95，以及图谱正确路径率和证据覆盖；先区分原文召回与记忆召回。
