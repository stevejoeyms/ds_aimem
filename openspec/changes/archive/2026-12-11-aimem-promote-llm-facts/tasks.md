# Tasks: 模型事实由 sync 收尾晋级，面板去掉阈值

## 1. OpenSpec 与契约

- [x] 1.1 proposal / design / spec delta：MODIFIED `Owner-Only Digest Preferences`、`Guided LLM Tools`；ADDED `Model Fact Promotion on Sync`。
- [x] 1.2 定稿：阈值只从面板/管理端/MCP 退出，`config.json` 字段保留；插件版本 0.1.26。

## 2. 核心晋级

- [x] 2.1 `scheduler.py`：`LLM_AUTO_PROMOTE`、`promote_llm_candidates`，`sync()` 收尾调用；`digest()` 复用常量。
- [x] 2.2 单测：0.95 → active；0.89/0.5 留在 candidate；rejected 不复活；二次调用 0 行。
- [x] 2.3 集成：无 LLM 任务的 sync 仍会补晋级已有候选，counts 同步变化。

## 3. 交互面收口

- [x] 3.1 `client.cjs`：删输入框/校验/字段，补「≥0.9 自动生效」说明；payload 只含 enabled/allowed_sources/model。
- [x] 3.2 `aimem-admin.js`：白名单去掉 threshold；带该键返回 invalid_request。
- [x] 3.3 `plugin_runtime.py`：`admin_set_llm` 去掉 threshold 读写；status 不再返回 threshold；`configure_llm` 去掉参数。
- [x] 3.4 文档：README / STATUS / ARCHITECTURE / PITFALLS / config 注释。

## 4. 验证

- [x] 4.1 核心 Gate：`test_plugin_runtime`、`src/aimem/tests`、Node 面板/管理端/桥测试。
- [x] 4.2 Windows/DSH Gate：打包 0.1.26 → 安装到本机 profile（MCP 子进程自动重启为 0.1.26）→ 真模型抽 3 条（0.9/0.95）→ `sync` 后全部 `active` 且 `store.search(status=active)` 命中；0.5 候选在单测中保持候选。
- [x] 4.3 `openspec validate --all --strict`；盲评一轮并修完发现。

## 5. 发布与归档

- [x] 5.1 版本 0.1.26，构建 `local-aimem-memory-0.1.26.tgz`（79,823,029 B，SHA-256 `b08551908cb6c2b5089fe521449e0c3318d51054fac54b27b63b6c1f2be1fb5e`）。
- [x] 5.2 提交 ds_aimem；归档 OpenSpec change。

## Adversarial cases

1. `confidence` 恰好 0.9 → 晋级（边界含等号）。
2. 候选已被 `reject` 或 `retract` → 晋级 SQL 不命中，状态不变。
3. `confidence` 列是 NOT NULL，NULL 写入被 schema 拒绝；SQL 仍用 `COALESCE` 兜底。
4. sync 在没有新会话、没有 LLM 任务时仍补晋级（升级前卡住的候选）。
5. 旧面板固执发送 `threshold` → 保存被拒且配置不变。
6. 配置里已有 `auto_promote_threshold=0.85` → 面板保存后该键仍保留，不被覆盖。
7. 模型调用失败（桥不可用）→ 不产生候选，晋级 0 行，规则/向量照常完成。
8. `configure_llm` 旧调用带 `auto_promote_threshold` → schema 无该参数，值被丢弃，配置不写该键。

## Gates

- **Cross-Platform Core Gate**：2.2/2.3 的 Python 单测与集成；3.3 的 MCP 测试；adversarial 1–4、7–8。
- **Windows/DSH/Local-BGE Gate**：4.2 的面板截图、真模型 sync、recall 可见性；adversarial 5–6 的面板/配置行为；0.1.26 安装与重载。
