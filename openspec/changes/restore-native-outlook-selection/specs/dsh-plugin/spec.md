## ADDED Requirements
### Requirement: Native Outlook selection by count
设置记忆 MUST 提供 1、3、5 和自定义 1–20 个邮件目录，逐次使用经典 Outlook 原生单选，整组确认且身份不重复。
#### Scenario: AC-01 Multiple selections
- **WHEN** 用户指定 5 并确认五个不同目录
- **THEN** 弹出五次单选和一次汇总确认，保存确切目录并自动分批初始化，无需逐轮催促
#### Scenario: AC-02 Abort
- **WHEN** 任一步取消、身份重复或变化、配置过期、最终拒绝
- **THEN** 不提交本次授权，不启动新任务
#### Scenario: AC-03 Bad input
- **WHEN** 数量非整数、越界、同时提供 folders、使用旧 pick
- **THEN** 在弹窗前拒绝并给出参数提示
