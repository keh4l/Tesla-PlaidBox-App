# 自定义 PlaidBox 软件源

- `index.json`：`tesla-appstore-index/v2` 格式的源索引（当前为空骨架）。
- 构建脚本将把 `.tpkg.tar.gz` 和图标放到 `source/pkgs/`、`source/icons/`，并写入对应 `package_url`、`sha256` 与兼容性字段。
- 发布时把 `source/` 目录作为静态站点托管，在 PlaidBox App Store 中添加该 `index.json` 的 URL。
