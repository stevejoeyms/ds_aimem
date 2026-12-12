# AIMEM：带原文证据的本地 AI 记忆

AIMEM 把授权的本地会话整理进 SQLite 台账。新对话可以按需找回以前的约定、决定和原句，而不必把整段历史交给模型。知识图谱、全文索引和向量索引都是可重建的；它们不决定一条记忆是否有效。

| 想了解 | 从这里开始 |
| --- | --- |
| 为谁做、解决什么问题、哪些事明确不做 | [产品设计](docs/PRD-AIMEM.md) |
| 从采集到检索的流程、权限与恢复边界 | [技术方案](docs/ARCHITECTURE.md) |
| 已实现、试点、未实现与验收缺口 | [交付状态与路线图](docs/STATUS.md) |
| DeepSeek Harness 插件操作 | [插件使用说明](dsh-plugin/README.md) |

## 快速开始

需要 Python 3.10+。第一次试用建议设置独立的 `AIMEM_HOME`，先检查配置再启用真实采集。可选依赖包括 MCP、中文分词、zstd 和 Windows 经典 Outlook COM。

```bash
python -m pip install -e '.[all]'
aimem --help
aimem graph --help
python -m unittest discover -s src/aimem/tests
```

初始化和检查：在隔离目录中运行 `aimem init` 和 `aimem status`。配置采集源后才执行 `aimem sync`；它会读取本机输入并写本地台账。通用 CLI 和 DeepSeek Harness 插件的工具与配置有差别，不要用旧 CLI 定时命令替代插件的 `sync_now`。插件是 Windows 试点，本仓库提供源码，不是可直接安装的 Windows 包；与历史包同名的源码字段不代表本提交已重新打包。构建脚本仍依赖固定基线包和离线依赖，见技术方案。

## 目前图谱怎么用？

例如，排查「报价系统依赖哪些系统，谁明确提过」时，可以在 CLI 里查询两跳关系，再打开每段路径的来源核对：

```bash
aimem graph --node "报价系统" --rel "依赖" --depth 2 --evidence-only
```

普通聊天的 `recall` 不遍历图谱；它查的是原文证据和生效记忆。自动串起多个项目、人员和系统来回答问题，仍未交付。

## 使用前要知道

- 同步由本人或本人配置的定时器触发；插件不会自行创建任务。Outlook 授权与纳入某次插件同步分开，普通回忆不查邮件。
- 插件的模型抽取默认不发送会话；开启还需要逐来源允许。引用进对话的摘录会随该对话发送给模型、保存或分享，不能再视为只留在本机。
- 备份与审计日志都可能含敏感信息。请按技术方案单独保护，不要上传到 GitHub，也不要把同盘副本当成异机备份。
- 本项目按 [MIT 许可证](LICENSE) 发布；宿主和第三方依赖遵循各自许可。

## 0.1.27 源码更新

本版增加 v4 数据库升级备份、写入脱敏、可选 q1 评分、Outlook 历史分批同步、最近邮件回执与运行时代码检查。升级及降级步骤、配置示例、构建依赖见 [插件说明](dsh-plugin/README.md)。本机验证与待验收项目见 [OpenSpec 记录](openspec/changes/harden-memory-sync/verification.md)。
