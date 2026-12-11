# Design: sync 收尾晋级模型事实；阈值退回配置文件

## 现状与问题

- `_process_session` 对规则候选：`auto = source in AI_LOG_SOURCES and confidence >= cfg.auto_promote_threshold`，阈值 0（默认）时全部直接 `active`。
- `llm_extract.ingest` 对模型事实一律写 `candidate`，置信度是模型自报（0–1），引句已逐字锚定。
- `digest()` 才把 `llm:*` 且 `confidence >= 0.9` 的候选改成 `active`；但插件 `_sync_and_record` 只调 `sync()`，`digest()` 没有调用点（CLI 的 `sync --digest` 才有）。
- 结果：DSH 里模型抽出的事实永远是候选，`recall`（只查 `active`）看不到；面板「候选」只增不减。
- 面板的阈值只影响规则候选的写入状态；调高后既不会进入审核流，也不会被插件晋级，等于把事实藏起来。

## 决定 1：在 `sync()` 收尾做幂等晋级

新增：

```python
LLM_AUTO_PROMOTE = 0.9

def promote_llm_candidates(conn, *, now=None) -> int:
    cur = conn.execute(
        "UPDATE memory SET status='active', valid_from=COALESCE(valid_from, ?), updated_at=?"
        " WHERE status='candidate' AND source_type LIKE 'llm:%'"
        " AND COALESCE(confidence, 0) >= ?", (now, now, LLM_AUTO_PROMOTE))
    conn.commit()
    return cur.rowcount
```

放在 `sync()` 的 LLM 池写库之后、邮件增量之前，**每次 sync 都跑**（不只是有 LLM 任务时），这样：
- 新抽出的高置信事实当次可见；
- 升级前卡住的候选也会被补上；
- 重复跑是 0 行更新（幂等）。

只晋级 `llm:%`，不碰邮件/文档/规则候选：`email_auto_promote=false` 的审核语义不被插件绕过。`digest()` 的内联 SQL 改用同一常量，避免两处 0.9 漂移。

## 决定 2：阈值退出交互面，字段保留

- 面板删输入框，`saveLlm` 只发 `{enabled, allowed_sources, model}`。
- `aimem-admin.js` 的 `validSave` 白名单去掉 `threshold`，带该键即 `invalid_request`。
- `plugin_runtime.admin_set_llm` 不再读写该键；status 的 `llm` 不再返回它。
- MCP `configure_llm` 删除 `auto_promote_threshold`，避免 agent 再把事实藏起来。
- `Config.auto_promote_threshold` 保留（默认 0），只由 `config.json` / CLI 使用；`_process_session` 行为不变。

不删字段的原因：核心/CLI 仍可能按文件配置；删字段会让旧配置在 `Config.load` 里变成未知键，收益为零。

## 失败与降级

- 晋级是一条本地 UPDATE；失败则 sync 抛错、回执记 failed，不会静默假装成功。
- 没有 LLM 任务时也执行晋级，只影响已有候选，不产生模型调用。
- `rejected/retracted/superseded` 不在 `status='candidate'` 条件内，不会被复活。
- 低置信模型候选仍留在 `candidate`，行为与 README 一致；本次不新增审核 UI。

## 兼容性

- 旧客户端若仍发送 `threshold`：服务端拒绝并提示保存失败；插件更新时客户端同包，重载后消失。
- 旧 `config.json` 的 `auto_promote_threshold` 原样保留，不被面板覆盖；CLI 行为不变。
- 插件版本 0.1.26；便携包 1.0.5 未重建，仍带 0.1.25。

## 测试

- 核心：0.95 晋级、0.89/0.5 保留、`rejected` 不复活、重复调用 0 行。
- 集成：无 LLM 任务的 sync 也会补晋级；`counts.active/candidate` 同步变化。
- 面板：无阈值文案、payload 三键、保存后配置无新键。
- 管理端：带 threshold 被拒；已有键保存后保留。
- MCP：schema 无 threshold；`configure_llm(model=...)` 仍可用。
- Windows/DSH：装 0.1.26，面板截图，真模型抽 2 条不同置信度事实跑 sync，recall 可见高置信那条。
