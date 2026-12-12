## Why
个人历史应当可查，项目内的要求不应自动改变所有新会话。设置面板要简洁，同时保留用户原有配置和手动入口。

## What Changes
- P0 保护历史与偏好的边界，验证撤回行为，避免切换模型丢失来源授权及未授权邮箱阻塞普通同步。
- P1 简化面板，建立召回基线，再验证时间与项目加权。
- P1 延续个人偏好与历史场景。评估在可控磁盘开销下留存授权原文，使源文件改名、搬迁或暂时不可用后仍能回查上下文。
- 当前只登记计划。T1 单机单人可信环境，不引入用户每日审核、项目管理、实体合并、图谱或时间线界面。

## Impact
- Affected specs: dsh-plugin
- Affected code: dsh-plugin/client.cjs, dsh-plugin/plugin_runtime.py, src/aimem/preferences.py and retrieval tests.
