# 应用包

每个子目录对应一个 PlaidBox 应用包源码；构建时以 `tpkg.json` 中的 `app_id` 作为顶层目录并产出 `.tpkg.tar.gz`。

- `allplay/`：`tesla-plaidbox.allplay`，AllPlay 无线 CarPlay 控制台与 L4 伴生服务。
- `szk-patches/`：`tesla-plaidbox.szk-patches`，SZK 功能管理器的本地骨架。

AllPlay 的部署归档只在构建时从只读的 `reference/allplay/` 复制并校验，不在源码树中重复保存。
SZK 骨架不包含 SZK 脚本、Python 运行时或自动恢复流程。
