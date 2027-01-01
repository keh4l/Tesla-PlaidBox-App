# 在线 PlaidBox 软件源

GitHub Pages 地址：

```text
https://keh4l.github.io/Tesla-PlaidBox-App/index.json
```

- `index.json`：`tesla-appstore-index/v2` 索引，默认使用 GitHub Pages 基址。
- `index.json.sig`：索引精确字节的 ECDSA P-256 签名（Base64 DER），随索引一起发布。
- `pkgs/`：已提交的 `.tpkg.tar.gz` 发布产物。
- `icons/`：已提交的商店图标。
- `.nojekyll`：GitHub Pages 静态发布标记。

## 构建与签名

```sh
bash scripts/build-all.sh
bash scripts/sign-index.sh sign \
  --key-file "$HOME/.config/tesla-plaidbox-app/index-signing-key.pem"
python3 scripts/verify_source.py source --require-signature
```

`build-all.sh` 默认使用 `https://keh4l.github.io/Tesla-PlaidBox-App`；用 `scripts/build-index.sh <base-url>` 可以显式指定其他基址。签名脚本会把公钥 PEM 与 `pubkey_sha256` 写入索引的 `repo`，并生成 `index.json.sig`。私钥保存在仓库外，不能提交。

## 发布

`.github/workflows/pages.yml` 在 `main` 推送后运行测试、校验索引 URL/文件哈希/ECDSA 签名，再把 `source/` 通过 GitHub Pages 官方 Action 部署。`source/pkgs/` 和 `source/icons/` 是受版本管理的产物，构建后需要随索引一起提交，确保线上 URL 对应真实文件。

## 在 PlaidBox 中添加

- 在软件源中添加 `https://keh4l.github.io/Tesla-PlaidBox-App/index.json`。源 ID 为 `tesla-plaidbox-app`。
- 当前索引已签名。PlaidBox 首次添加时使用 TOFU 固定公钥指纹，后续换钥需要明确的重新信任流程。
- 签名源会按应用请求的权限等级安装；本项目的两个应用请求 L4。只有未签名调试源才会被商店默认降为 L1，此时才需要手动选择 L4。
- 应用 ID 固定为 `tesla-plaidbox.allplay` 与 `tesla-plaidbox.szk-patches`，符合 PlaidBox 的 `<vendor>.<app>` 校验规则。
- AllPlay 首次 L4 安装不会自动启动；确认车辆 Ready + P 挡后，需在控制页手动点击“启动”。启动/重启会在后台核对 P 挡和车速。
- 详细的首轮流程、签名方案和 1.0.0 → 1.0.1 升级测试见 [docs/first-run-and-signing.md](../docs/first-run-and-signing.md)。

SZK 管理器 0.2.2 已在本地构建并签名（待发布），兼容范围 `2026.26.300`–`2026.26.300.12`，写入带 P 挡+零速硬门控；本轮不连接车机。安装后仍需按功能逐项确认，自动恢复关闭，卸载前需逐项回滚。
