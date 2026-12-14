## Cross-Platform Core Gate
macOS 上 openspec validate --all --strict 12 项通过。核心 unittest 231 通过、1 跳过（可选 openpyxl），dsh-plugin Python 66 通过、Node 32 通过、1 跳过（Windows admin）。回环测试在允许本地端口后通过。
AC-01 模拟原生 COM 选择 1、3、5、8、20 个目录，核对调用次数、一次汇总确认与自动分批提示。使用真实数据库和模拟邮箱验证 5 个目录各 8505 天、7 轮完成。AC-02 覆盖第二次取消、重复路径、重复身份、拒绝与并发变更。AC-03 验证旧 pick、布尔、非整数、越界及缺字段均不弹窗。
## Windows/DSH/Local-BGE Gate
本机无 Windows Outlook。连续弹窗、前台焦点、真实导入及索引按 E2E.md 待验，未归档。
