## macOS regression
- openspec validate --all --strict 通过 11 项。git diff --check 通过。
- TMPDIR=/private/tmp PYTHONPATH=src python -m unittest discover -s src/aimem/tests 通过 231，跳过 1。部分 SQLite 连接产生 ResourceWarning。回环用例获准在沙箱外重跑。
- dsh-plugin 下 python -m unittest discover 通过 65。node --test *.test.* 通过 32，跳过 1，桥接回环用例在沙箱外通过。
- 用真实 SQLite、窗口计划和进度提交，模拟 Outlook COM 空邮箱。5 个目录各 8505 天，默认每轮每目录 40 窗，7 轮连续覆盖至初始截止点。另用两个目录、90 天、每轮每目录一窗，启动两次工作循环，3 轮完成且不再扫描。仅模拟扫描，未测真实邮件吞吐。
- 验证暂停/恢复、扫描时取消、身份替换、配置变化、过期控制请求、重复目录、选框取消、三轮停滞、旧邮件回执隔离。PowerShell 解析及单选中文 JSON 结构通过，未运行 WinForms。
## Package
使用 build_release.py 和核验过 SHA256 的 0.1.32 依赖构建 0.1.33。比较 2327 个文件，变更或新增 13 个，vendor、embed 和 licenses 未变。test-mcp-vendor.py 通过模块路径检查和缺 DLL 反例。包 SHA256 为 df76ba8d56096c2c1d5105989e82b1cd137d2400204f107d6158a25c27711bbb。
## Pending
见 E2E.md 中 0.1.33 Windows 验收。DSH 实机进程生命周期、WinForms 多选、经典 Outlook、实际本地 BGE 尚未验证。待真机和 1+1 盲审后归档。
