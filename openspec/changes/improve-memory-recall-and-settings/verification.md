# 阶段验收

365163d，macOS，Python 3.13.12，Node 26.14.0。先复现未过滤 /chat、项目 A 影响全局、只改模型覆盖其他来源、未授权邮箱导致同步没有启动。修改后执行以下命令。

- PYTHONPATH=src python -m unittest discover -s src/aimem/tests，222 项中 221 通过、1 跳过。/private/tmp/aimem-p0-core.log。部分既有测试报告 SQLite ResourceWarning。
- dsh-plugin 目录下 PYTHONPATH=../src python -m unittest test_plugin_runtime，40 通过。/private/tmp/aimem-p0-plugin.log。
- 同目录 node --test，30 项中 29 通过、1 跳过。/private/tmp/aimem-p0-node.log。
- openspec validate improve-memory-recall-and-settings --strict 通过。

| 场景 | 证据 |
| --- | --- |
| AC-M1 | test_private_summary.py 临时 DSH 会话 → scheduler.sync → 两条提取 → 真实本地 HTTP 接收 → SQLite。跟随、固定和直连，无原值，回放 503 后重跑仍脱敏，过滤故障零请求，原始错误未写样本，两位客户的不同号码区分，同号前缀一致。1 条决策、2 实体、1 关系，伪引句被拒，重复同步无新增调用。桥接接收端为模拟宿主，尚未验证真实 Windows DSH 模型端及模型回答质量。规则快照对应 ds_privacy 85a504b，SHA256 216c242271d5fe025257819a330a4420c1fe5200d6fc7e3bd54143eb0b1e5301。 |
| P0-1 | test_preferences.py 和 index.test.mjs 验证限定、全局、否定、旧快照和任意指令拒绝。历史指令在模型侧的遵循情况待实测。 |
| P0-3 | client.test.cjs、test_plugin_runtime.ScopeSettingsTest 验证多来源不改、DSH 单独增删和 Outlook 无授权时仅同步会话。 |
| P1-1 | React 测试保留操作入口与失败明细，未验证 Windows 真实布局。 |

## 原文与召回

f58e6f2，环境和回归命令同上，核心 231 项中 230 通过、1 跳过，插件 Python 40 通过，Node 30 项中 29 通过、1 跳过。日志 /private/tmp/am-recall-{core,plugin,node}.log。共 299 通过，2 跳过。P0-2 与 AC-M2 见 test_retained 的清理、重导、恢复、原文与助手隔离、撤回后语义候选、图谱重建，以及 test_evidence_retrieval 的邮件撤回。先复现独立图谱边与旧台账接口仍可返回撤回证据，已统一查询可见性。P0-1 历史命令测试验证存储检索无执行副作用，不能证明任意模型会遵循指令。

P1-2 至 P1-5，PYTHONPATH=src python -m aimem.tests.recall_benchmark。基线 365163d 使用同一合成生成器，原始摘录和默认排序。按主题、尾部原因、助手提议、无答案各 20 次。计分为 Top3 中含正确原会话，末列为空题返回任意结果的次数。仅测本地检索，未接入真实 BGE。

| 数据 | 主题 | 尾部 | 提议 | 误召回 | 中位 / P95 毫秒 | 库页 / 单快照字节 |
| --- | --- | --- | --- | --- | --- | --- |
| 60 会话基线 | 20 | 0 | 0 | 0 | 0.725 / 0.777 | 610304 / 610304 |
| 60 会话候选 | 20 | 20 | 20 | 0 | 3.306 / 3.449 | 778240 / 778240 |
| benchmark(1000) | 20 | 20 | 20 | 0 | 53.025 / 54.155 | 7925760 / 7843840 |

60 会话下单快照增长约 27.5%，不计 WAL、文件系统和迁移前备份。重复导入与改名不增加正文 blob，新增出处仍占空间。全文后备匹配需解压扫描，未验证长期大库。test_retained 的 AC-M3 同名项目新记录默认排第一，明确旧项目路径或日期时旧记录由第 2 升至第 1；只给目录名不调整。旧邮件晚入库按发生时间，明确日期可提前。检索阶段无需重述背景即可取得相邻发言，但模型的回答质量、追问轮数和真实使用效果未验证。

Windows 补验保留 DSH 真实后台总结接收端、配置保存、入口布局、撤销授权后同步、连续空闲、真实 BGE 与跨会话回答。需检查生效模型、实际接收、独立盲审、发布描述与归档，未运行不得当作通过。

## 追加 AC-M1 上游实测
2026-12-12 执行 python integration/summary_host.py。真实 DSH 0.2.2-rc.5 headless 加载生产 createLlmBridge，隔离 HOME 和模拟 SSE 上游。由合成 DSH 记录触发 scheduler.sync，跟随模型及显式固定路由分别调用事实提取和实体关系提取。上游四份完整请求分别包含八种代号，无八类原值。同号不同格式一致，两位客户可区分。每次落库 1 条决策、2 个实体和 1 条关系。直连与故障重试见 test_private_summary.py。未接真实客户数据、未评估真实模型的总结准确率。
第一次捕获全部请求但 headless 在 35 秒超时。修正闲置桥监听器生命周期后正常退出。同步 ds_privacy 0aa3f26 日期校验。再跑 core 230 通过 1 跳过，plugin 40 通过，Node 29 通过 1 跳过。现有 SQLite ResourceWarning 仍见于 core。未跑 Python 3.10 实机。
