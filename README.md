# AIMem · 本地记忆

换了对话，仍能找回上次的决定和原话。试着问「@aimem 上次为什么把上线时间改到周五？给我看当时的讨论。」

1. 在「本地记忆」点「设置记忆」，发送预填问题，选择对话来源和可选的 Outlook 范围。首次选邮件时，先选数量（1、3、5 或自定义 1–20 个），再在经典 Outlook 弹窗里逐个选择文件夹，最后统一确认。确认后自动分批导入指定范围，面板可查看进度、暂停或取消。完成后不会定期收信。
2. 新对话会在空闲时同步。急用时点「立即同步」并发送，无需每天手动操作。
3. 只想检索原文，无需启用模型。需要 AI 总结时，在面板选择模型，另开对话明确授权，例如「启用记忆总结，只允许发送 DSH 会话，保留当前模型」。在「设置记忆」中分别选择是否总结历史和新增内容。

保存模型不会自动授权。总结前会按规则脱敏，引用到聊天里的原文会随本轮对话发给当前模型。请保管好本地台账。详见[插件说明](dsh-plugin/README.md)。

<details><summary>命令行安装与自检</summary>

> 环境要求：Python 3.10+。首次试用建议设置独立的 `AIMEM_HOME`，确认配置无误后再开启真实同步。

### 1. 安装与自检

```bash
python -m pip install -e '.[all]'
aimem --help
python -m unittest discover -s src/aimem/tests
```

### 2. 初始化与同步

```bash
# 在隔离目录中初始化并检查状态
aimem init
aimem status

# 配置采集源后执行同步
aimem sync
```

### 3. 图谱溯源示例

```bash
aimem graph --node "报价系统" --rel "依赖" --depth 2 --evidence-only
```

---

</details>

## 更多文档

| 想了解 | 查看 |
| --- | --- |
| 产品定位与边界（做什么 / 不做什么） | [产品设计](docs/PRD-AIMEM.md) |
| 采集、检索与恢复架构 | [技术方案](docs/ARCHITECTURE.md) |
| 当前交付状态与路线图 | [交付状态与路线图](docs/STATUS.md) |
| DeepSeek Harness 插件操作与配置 | [插件使用说明](dsh-plugin/README.md) |
| 后台总结与抽取 E2E 测试 | [E2E 用例与待验项](E2E.md) |
