## Decisions
沿用 0.1.32 的 Outlook STA PickFolder 接口，移除 PowerShell 和 WinForms 目录树依赖。用原有 20 个文件夹上限，1、3、5 是快捷选项，自定义支持 1–20。对话先说明会弹出多少次。选择在锁外进行，核验路径和双 ID 后汇总确认，写入前持锁复核配置和修订。失败或取消整组作废，不隐式重试。保留 mail.background 和旧授权复用，默认新选走固定范围的后台初始化。
## Compatibility
替代 outlook-initialization 中的树选择及 pick=true。旧参数明确提示改用 pick_count，禁止隐式降级到一个目录。启动、空闲、手动同步和任务控制不变。
