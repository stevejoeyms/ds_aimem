## Why
个人历史应当可查，项目内的要求不应自动改变所有新会话。设置面板要简洁，同时保留用户原有配置和手动入口。

## What Changes
- 统一优化项见[产品定位与核心使用场景](product.md)，作为后续需求取舍、GitHub 简介和插件安装后描述的依据。
- P0 保护历史与偏好的边界，验证撤回行为，避免切换模型丢失来源授权及未授权邮箱阻塞普通同步。
- P1 简化面板，建立召回基线，再验证时间与项目加权。
- P1 延续个人偏好与历史场景。评估在可控磁盘开销下留存授权原文，使源文件改名、搬迁或暂时不可用后仍能回查上下文。
- T1 单机单人可信环境，不引入用户每日审核、项目管理、实体合并、图谱或时间线界面。

## Impact
- Affected specs: dsh-plugin
- 后台事实与关系提取统一先脱敏，模型接收端按 AC-M1 验证。
- Affected code: src/aimem/scheduler.py, src/aimem/llm.py, src/aimem/embed.py, dsh-plugin/client.cjs, dsh-plugin/plugin_runtime.py, src/aimem/preferences.py and retrieval tests.
