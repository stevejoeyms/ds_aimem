# aimem 业务关系图谱

图谱是同一 SQLite 库内的派生索引，不是第二套事实库。`sync`、`digest`、恢复备份和手动重建沿用同一个投影。已有定时任务不用修改。默认开启；将配置中的 `graph_business_relations` 设为 `false` 后重建，只移除新增的业务关系，不影响旧技术关系、台账、FTS 或 BGE。

- PRD：`需求 → requested_template → 明确版本 → version_of → 模板家族`。不推断最终采用或「最新版」对应的版本。
- SQL：`查询请求 → requested_query_target → 表`，以及 `查询请求 → requested_match_field → 字段`。字段按表全名区分；允许用短字段名同时查多个表。当前只识别明确的一类 Spark SQL 双字段匹配请求，不是 SQL 执行记录或数据血缘。
- 每条边返回证据位置；仅基于本地原始用户会话的有限规则，不新增云端调用。未命中时使用普通记忆检索或原文检索；图谱不是完备清单。

```powershell
aimem graph --rebuild
aimem graph --node "智能体 PRD 模板" --depth 2 --evidence-only --json
aimem graph --node case_resolve_method --depth 2 --evidence-only --json
```

MCP 可用 `memory_graph` 执行相同的关系查询。已有 MCP 进程若仍运行旧代码，需要重连以使用字段短名查询。
