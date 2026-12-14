## macOS
- openspec validate outlook-picker --strict 通过。
- TMPDIR=/private/tmp PYTHONPATH=src python -m unittest discover -s src/aimem/tests 231 通过、1 跳过。首次运行受端口和临时目录软链接限制，改用真实路径并允许回环后通过。
- dsh-plugin 下 python -m unittest discover 57 通过。node --test *.test.* 31 通过、1 跳过。
- 模拟 COM 与本机确认框，覆盖新配置多目录、拒绝、取消、异常、同名身份变化、并发改配置、再次被动同步跳过邮件。点名搜索和读取也校验已有身份绑定。
## 待 Windows 实测
- 经典 Outlook 已登录，用测试邮箱在 DSH 设置记忆选择两个目录，确认授权列表、首次同步范围及再次打开时可复用。检查弹窗前台可见性和工具超时。
- 分别取消选择、拒绝授权、关闭经典 Outlook 且无可用配置，检查未写授权、可跳过后继续。未进行真机验证或归档。

## Windows 插件包
从 rc.13 中校验过 SHA256 的 0.1.31 包复用 Windows 依赖、模型和许可证，使用 build_release.py 构建 0.1.32。逐文件比较 2325 个文件，只有版本、说明、前端、运行时与 Outlook 实现变化。test-mcp-vendor.py 模块路径和缺 DLL 反例通过，未加载 Windows 原生库。
