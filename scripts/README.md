# 构建、签名与测试脚本

- `build-app.sh <allplay|szk-patches> [options]`：调用 `build_app.py`，生成 `<app_id>-<version>.tpkg.tar.gz`，默认同步到 `source/pkgs/`，并把商店图标同步到 `source/icons/`。
- `build-index.sh [base-url] [output]`：扫描 `source/pkgs/`，生成 `tesla-appstore-index/v2` 索引。默认 base URL 为 `https://keh4l.github.io/Tesla-PlaidBox-App`。
- `build-all.sh [base-url]`：构建两个应用并重建 `source/index.json`。
- `generate-index-key.sh [private-key-path]`：生成离线 ECDSA P-256 签名密钥，默认写到仓库外的 `~/.config/tesla-plaidbox-app/index-signing-key.pem`，并打印公钥指纹。
- `sign-index.sh sign|verify`：给 `source/index.json` 写入公钥并生成/验证 `source/index.json.sig`。
- `verify_source.py`：校验在线源基址、包与图标 URL、本地文件哈希/大小和 ECDSA 签名；GitHub Actions 发布前执行。
- `test-local.sh`：在临时目录内运行 `scripts/tests/test_local.py`，不会连接车机或执行真实 SZK 流程。

## 示例

```sh
bash scripts/build-all.sh
bash scripts/sign-index.sh sign \
  --key-file "$HOME/.config/tesla-plaidbox-app/index-signing-key.pem"
python3 scripts/verify_source.py source --require-signature
bash scripts/test-local.sh
```

`build_app.py` 校验：

- `tpkg.json` 的 app_id（`<vendor>.<app>` 小写字母/连字符）、版本、L4 和必填文件；
- payload 文件存在于仓库内、SHA-256 匹配且不会逃逸包目录；
- PNG 图标大小不超过 PlaidBox 的 256 KiB 图标限制；
- 包内无符号链接，tar 顶层目录必须是 app_id，并做确定性时间戳/属主规范化。

`build_index.py` 会从包内 `tpkg.json` 取元数据，重新计算 sha256 和大小；每个入口都指向同一 Pages 基址下的包和图标。签名流程使用 ECDSA P-256，签名内容是 `index.json` 的精确字节，`.sig` 文件是 DER 签名的 Base64 文本。

首轮线上安装、签名托管与 1.0.0 → 1.0.1 升级测试方案见 [../docs/first-run-and-signing.md](../docs/first-run-and-signing.md)。
