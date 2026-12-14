## ADDED Requirements
### Requirement: Outlook folder selection during onboarding
设置记忆 MUST 在选邮件后提供本机选取或跳过，新增授权只接受用户在经典 Outlook 选定并确认的确切目录。
#### Scenario: First use
- **WHEN** 用户确认选取并同意授权
- **THEN** 仅保存已核验身份的目录并按确认范围同步一次
#### Scenario: Cancel or unavailable
- **WHEN** 取消或 Outlook 不可用
- **THEN** 不改配置，不读邮件，允许确认跳过后继续其他来源
