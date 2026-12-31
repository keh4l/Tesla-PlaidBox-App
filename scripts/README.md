# 构建脚本

计划：

- `build-app.sh <app_id>`：打包 `apps/<app_id>/` 为 `<app_id>-<version>.tpkg.tar.gz`。
- `build-index.sh`：扫描 `source/pkgs/`，生成 `source/index.json`。
- `sign-package.sh`：可选，给 `.tpkg.tar.gz` 生成 `tpkg.manifest.json`、签名与公钥。

当前为骨架。
