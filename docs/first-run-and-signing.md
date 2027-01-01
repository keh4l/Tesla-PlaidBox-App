# 在线源验证、签名与发布方案

当前目标是在线 GitHub Pages 源，而不是车机本地 `file://` 源：

```text
源索引：https://keh4l.github.io/Tesla-PlaidBox-App/index.json
索引签名：https://keh4l.github.io/Tesla-PlaidBox-App/index.json.sig
安装包：https://keh4l.github.io/Tesla-PlaidBox-App/pkgs/
图标：https://keh4l.github.io/Tesla-PlaidBox-App/icons/
```

仓库 `keh4l/Tesla-PlaidBox-App` 当前为公开仓库。下列车机步骤仍未执行；先完成只读预检，安装/卸载和 SZK 操作继续按分步确认执行。

## 1. 发布策略

采用“提交构建产物，由 GitHub Actions 校验后部署”的策略：

- `source/pkgs/`、`source/icons/`、`source/index.json`、`source/index.json.sig` 是受版本管理的发布产物，不再被 `.gitignore` 忽略。
- `.github/workflows/pages.yml` 在 `main` 推送或手动触发时执行：
  1. 运行 `scripts/test-local.sh`；
  2. 用 `scripts/verify_source.py --require-signature` 检查索引基址、包/图标 URL、本地文件是否存在、SHA-256/大小和 ECDSA 签名；
  3. 通过官方 `actions/upload-pages-artifact` 与 `actions/deploy-pages` 把 `source/` 发布到 GitHub Pages。
- 线上索引里的 URL 直接对应同一提交中的真实文件，不会出现“CI 重建后哈希漂移”的时间差。
- 版本升级时删除旧版本不是必须的；保留旧包可支持商店选择版本或回退，索引可以同时列出同一 App 的多个版本。

## 2. 签名与安装权限行为

当前 `source/index.json` 由 ECDSA P-256 密钥签名：

- 公钥 PEM 和 `pubkey_sha256` 写在 `repo` 对象中。
- `index.json.sig` 是 `index.json` 精确字节的 ECDSA-SHA256 签名（DER 字节的 Base64 文本）。
- 公钥指纹：`00557ac77dd0191e7ac5322c4db3dd672e2470445e2a2e1de4038c2d3a836b1e`。
- 私钥不进入仓库、不进入 Pages 产物；它保存在维护者本机仓库外，并应由维护者单独备份。

PlaidBox 2.9.9 的权限默认行为已从源码核对：

- **签名源**：商店信任级别为 `signed`，安装时默认采用应用请求的权限等级。本项目的 AllPlay/SZK 包请求 L4，因此不再被强制降为 L1，也不需要手动调高到 L4。
- **未签名源**：`unverified` 来源在安装界面默认 L1；必须手动选择 L4（或在安装后调整）。这只是未签名调试路径，不是当前在线源的默认路径。
- 商店首次添加签名源时 TOFU 固定公钥指纹；之后换钥会触发指纹变更拒绝，必须准备明确的重新信任/换钥流程。

### 签名命令

```sh
# 首次生成密钥；默认写到仓库外的 ~/.config/tesla-plaidbox-app/index-signing-key.pem
bash scripts/generate-index-key.sh

# 生成索引并签名（build-all 默认使用 GitHub Pages 基址）
bash scripts/build-all.sh
bash scripts/sign-index.sh sign \
  --key-file "$HOME/.config/tesla-plaidbox-app/index-signing-key.pem"

# 本地校验
python3 scripts/verify_source.py source \
  --base-url https://keh4l.github.io/Tesla-PlaidBox-App \
  --require-signature
```

也可以由 CI 通过受保护的 `PLAIDBOX_INDEX_SIGNING_KEY` 环境变量提供私钥；当前已提交产物流程不需要把私钥放进 GitHub。无论哪种方式，私钥都只存放在受控位置，仓库中只保留公钥和签名。

## 3. 首轮在线安装与启动流程（待确认后执行）

1. **只读预检**：SSH 恢复后确认固件、PlaidBox 2.9.9、运行服务、AppArmor/工具、磁盘和当前源配置。SSH 不通或状态异常时停在预检。
2. **添加在线源**：在 PlaidBox 软件源中添加 `https://keh4l.github.io/Tesla-PlaidBox-App/index.json`，源 ID 应为 `tesla-plaidbox-app`。签名有效时状态应显示 TOFU 公钥已验签。
3. **安装 AllPlay**：当前线上版本为 1.0.0；本地待发布版本 1.0.1 将兼容范围扩展为 2026.26.300–2026.26.300.12。签名源默认沿用包请求的 L4，不需要手动选择；若商店仍显示权限页，其默认值应为 L4。未签名调试源才需要手动选择 L4。
4. **确认首次安装不自动启动**：安装后伴生服务只写心跳，控制页显示“等待首次启动”；不应创建 `/tmp/allplay-tesla`、启动 AllPlay、重启 QtCar 或启用 OTA 拦截。
5. **挡位检查**：车辆 Ready 且在 P 挡、车速为 0。先在非 P 挡/非零车速点启动，确认返回 `park_required` 且无动作；再回到 Ready + P 挡。
6. **手动启动**：点击“启动”，后台读取 `VAPI_shiftState` 与 `VAPI_vehicleSpeed`，通过后才解包、调用 `restart_media.sh`、注册 runit 服务并重启 QtCar。rootd 启动后按上游默认启用 `va-block`。
7. **停止/重启/自动启动**：控制页停止会请求 `va-block off` 并停止服务；用户停止后自动启动被阻止。首次手动启动成功后才记录 `user-started`，之后伴生服务启动时仍需 P 挡/零速检查通过才会自动启动。启动、重启、停止界面均提醒 Ready + P 挡。
8. **卸载**：通过 PlaidBox 卸载，等待异步清理；QtCar 内存注入项和 XPin 例外需要下一次 QtCar 或车机重启才完全消失，重启需另行确认。异常时按“停止 → 卸载 → 车机重启 → 安全 U 盘镜像恢复”的顺序处理。
9. SZK 管理器 0.2.2 已在本地构建（线上仍为 0.2.1），并带有 P 挡+零速硬门控及卸载 job 保护，但首轮不安装、不应用补丁；其自动恢复关闭，EAP/A 区不会自动恢复，卸载不自动回滚补丁。

## 4. 1.0.0 → 1.0.1 在线升级测试方案（后续执行）

以 AllPlay 作为升级对象。当前线上仍为 1.0.0；本地 1.0.1 已完成构建/签名/兼容范围调整，待发布确认。车机安装并验证 1.0.0 后再做以下步骤：

1. `apps/allplay/tpkg.json` 已在本地升到 `1.0.1`，补充兼容范围与 changelog（本地已签名，待发布确认）；发布后不要删除 `source/pkgs/tesla-plaidbox.allplay-1.0.0.tpkg.tar.gz`，以便商店保留旧版本回退。
2. 本地重新构建并签名：

   ```sh
   bash scripts/build-all.sh
   bash scripts/sign-index.sh sign \
     --key-file "$HOME/.config/tesla-plaidbox-app/index-signing-key.pem"
   python3 scripts/verify_source.py source --require-signature
   ```

3. 确认 `source/index.json` 中 AllPlay 同时存在 1.0.0（旧）和 1.0.1（新），新包的 `sha256`、文件大小与 `package_url` 一致；`source/index.json.sig` 已更新。
4. 提交并推送 `main`，等待 Pages workflow 完成；检查 `https://keh4l.github.io/Tesla-PlaidBox-App/index.json` 已包含 1.0.1，且新包 URL 可以下载、SHA-256 正确。
5. 在车机 PlaidBox 应用商店刷新/同步该源。预期目录对已安装的 AllPlay 显示可升级到 1.0.1（`update_available`/升级提示）。
6. 在车辆 Ready + P 挡下执行升级，确认安装后版本变为 1.0.1、包哈希与新索引一致，并验证升级过程不会在非 P 挡触发启动；回退时通过商店选择 1.0.0。
7. 记录源同步成功时间、旧/新版本和升级前后服务状态；如果商店没有提示升级，先检查索引缓存同步状态，不跳过验签或强制降级源。

该升级只有在完成只读预检并取得单独同意后才执行车机部分。

## 5. 发布检查清单

- [ ] `source/index.json` 使用 `https://keh4l.github.io/Tesla-PlaidBox-App` 基址。
- [ ] `index.json`、`index.json.sig`、`pkgs/`、`icons/` 均已提交并由 workflow 部署。
- [ ] 线上 URL 可下载，包 SHA-256/大小与索引一致，签名校验通过。
- [ ] 签名有效时商店按应用请求的 L4 安装；仅未签名源才需要手动选择 L4。
- [ ] 首次 L4 安装不自动启动 AllPlay，Ready + P 挡门控生效。
- [ ] 1.0.0 → 1.0.1 升级流程和回退路径已按上述方案验证。
- [ ] SZK 0.2.2 的自动恢复保持关闭，EAP/A 区不自动恢复；写入 P 挡+零速硬门控和卸载 job 保护已本地测试；实车逐功能验证尚未完成。
