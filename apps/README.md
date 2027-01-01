# 应用包

每个子目录对应一个 PlaidBox 应用包源码；构建时以 `tpkg.json` 中的 `app_id` 作为顶层目录并产出 `.tpkg.tar.gz`。

- `allplay/`：`tesla-plaidbox.allplay`，AllPlay 无线 CarPlay 控制台与 L4 伴生服务。
- `szk-patches/`：`tesla-plaidbox.szk-patches` 0.2.6，SZK 功能管理器；打包本地 SZK 引擎与 Python 运行时，按功能 ID 真实查询/应用/回滚，挡位/车速仅作诊断不阻断操作，卸载有 job 竞争保护。

AllPlay 的部署归档只在构建时从只读的 `reference/allplay/` 复制并校验，不在源码树中重复保存。
SZK 0.2.6 包含 SZK 核心脚本与 Python 运行时；自动恢复保持关闭，EAP/A 区不自动恢复，卸载不自动回滚补丁，仍需只读预检和逐功能实车验证。
