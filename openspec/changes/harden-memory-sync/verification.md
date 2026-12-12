# 0.1.27 验收记录

基线 b4551c8。代码及 README 的 Git tree 为 7556076fb104856dec5b57161a15085267bb1260（加入本变更 OpenSpec 文件前）。环境 macOS arm64，CPython 3.13.12，Node v26.14.0，源码插件测试模拟 Windows 模块。使用临时数据库和合成邮件，未连接个人邮箱或真实模型。

| 场景 | 实现和测试 | 观察结果 |
| --- | --- | --- |
| AC-01/02 | ledger.py、db.py，test_sync_hardening 中 redaction_and_replay、schema_upgrade | 重放后无明文，v4 备份保留旧数据，重复初始化成功，未来版本拒绝 |
| AC-03 | email/backfill.py、migrate.py、scheduler.py，test_sync_hardening 的 failure、gap、bound_folder 及原有 Outlook tests | 扫描与单封错误不推进，跨窗缺口续扫，换账号不继承。模拟后端到 SQLite 的测试先复现计数器缺失导致 0/2，再验证 2/2，重复运行 0 窗 |
| AC-04 | runtime_freshness.py、sync_receipt.py、client.cjs，test_changed_worker、ReceiptMergeTest 和 client.test.cjs | 内容变化告警、被动同步保留回执、失败明细交互通过 |
| AC-05/06/07 | scheduler.py、promote_policy.py，既有晋级用例和 test_model_only_and_read_only_preview | 默认边界回归、三态、邮件隔离、TTL、日志失败回滚和预演零写入通过 |

使用已安装项目依赖的临时虚拟环境，允许本机回环 HTTP 测试。完整日志在本机临时目录。

- 仓库根目录执行 `TMPDIR=/private/tmp PYTHONPATH=src python -m unittest discover -s src/aimem/tests`，217 项中 216 通过，1 跳过。/private/tmp/am-core.log。部分既有用例报告 SQLite 连接未关闭的 ResourceWarning。
- dsh-plugin 下执行 `PYTHONPATH=../src python -m unittest test_plugin_runtime`，38/38 通过。/private/tmp/am-plugin.log。
- dsh-plugin 下执行 `node --test`，29 项中 28 通过，Windows 打包树 admin runner 1 项跳过。/private/tmp/am-node.log。
- `openspec validate --all --strict --no-interactive` 6/6，`openspec validate --archived --strict --no-interactive` 4/4。
- `python dsh-plugin/build_release.py` 在缺少 dsh-plugin/build-assets/site-packages 处失败。原库没有可取用的 release。Windows x64、真实 Outlook COM、Harness 3.12、BGE 及模型准确率未验收。未完成独立 1+1 盲审，保留活动变更。
