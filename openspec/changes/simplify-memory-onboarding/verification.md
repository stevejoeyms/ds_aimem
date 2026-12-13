# 0.1.29 验证记录

2026-12-13，macOS arm64，Python 3.13，临时目录使用 /private/tmp，测试依赖含 XlsxWriter 3.3.5。首次使用 macOS 默认临时目录触发文档路径拒绝，改用无符号链接的真实目录后通过，未修改路径校验。

- 核心 unittest discover -s src/aimem/tests 通过 231 项，插件 unittest discover -s dsh-plugin 通过 53 项。13 项设置回归检查历史与新增四种组合、模型先配置、旧配置、无模型、撤权、断桥、过期确认、锁、崩溃后重开、长历史分批、Kiro 与 DSH 隔离、伪造文件夹、无效时间、通知和回复、入库前排除。Windows 导入条件和写配置锁在 macOS 测试中使用替身，数据库锁与本地索引使用实际实现。
- node --test dsh-plugin/*.test.* 通过 29 项，跳过 1 项 Windows 打包环境的管理进程测试。覆盖面板预填、模型切换、既有授权保留。引导约束由对话提示和专用工具参数共同实现。独立 configure_llm 工具仍在，未对任意模型行为作强制隔离保证。
- integration/summary_host.py 使用真实本机 DSH CLI 和模拟上游，两条路由共四次总结与关系请求，八类脱敏通过。策略组合测试在模型调用层捕获内容。未用真实客户数据。
- openspec validate --all --strict --no-interactive 通过 8 项。Windows 实机、经典 Outlook、离线 BGE、真实模型和归档前独立盲审未执行，保持变更开放。Windows 步骤见 E2E.md。
