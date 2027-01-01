# 架构与实现计划

## 1. PlaidBox 自定义源

PlaidBox 2.9.9 支持官方源和第三方源。源地址指向一个 `index.json`：

```json
{
  "schema": "tesla-appstore-index/v2",
  "repo": {
    "id": "tesla-plaidbox-app",
    "name": "Tesla PlaidBox Apps"
  },
  "packages": []
}
```

每个 `packages[]` 条目至少包含：

- `app_id`、`name`、`version`
- `package_url`（`.tpkg.tar.gz` 的 HTTP(S) 或 file URL）
- `sha256`
- `permission_level`（L1-L4）
- `compatibility`（`infoz` / 固件范围）
- `icon_url` / `summary` 等商店展示字段

实际字段以 PlaidBox 官方 `builtin/index.json` 的 `tesla-appstore-index/v2` 条目为准。自定义源通过商店的“软件源”功能添加；源可以签名（ECDSA P-256 / TOFU / source pinning）。

## 2. 应用包格式

`.tpkg.tar.gz` 解压后顶层目录必须是 `<app_id>/`：

```
allplay/
  tpkg.json
  webapp.json
  config
  icon.png
  store_icon.png
  http/
    index.html
    ...
  backend/
    helper.sh
  service/
    run
    stop
```

- `tpkg.json`：**PlaidBox 2.9.9 `install_extracted_pkg()` 强制要求的包元数据**（`app_id`、版本、类型、L4、权限、形态、兼容范围等）；缺失会被安装器拒绝。顶层目录名还必须与 `tpkg.json.app_id` 一致。
- 本地构建中的 `app_id` 使用合法的小写 `<vendor>.<app>` 形式，例如 `tesla-plaidbox.allplay`；不能直接使用无点的 `allplay`，`valid_webapp_id()` 会拒绝。
- `webapp.json`：PlaidBox WebApp 入口、窗口属性、允许的 URL 与图标。
- `config`：Chromium 实例配置，例如启动 URL、实例 ID、缓存与网络 profile。
- `backend/helper.sh`：L4 伴生控制脚本。PlaidBox 会以 root 调用，支持的入口包括：
  - `statusbar-<action>`
  - `switch-status` / `switch-toggle`
  - `subswitch-<action> <sub_id>`
  - `on-stop` / `on-uninstall`
  - `helper_args` 通过 WebApp bridge 传入时是**单个字符串**（例如 `status`、`logs rootd`、`radio bluetooth on`），脚本需要自行拆分，不能依赖 bridge 自动按空格分参数。
- `service/run`：L4 伴生服务主进程；PlaidBox 管理进程和 PID。

> 未发现通用的 `on-install` 钩子。要让“商店安装”直接启用 native 功能，使用伴生服务启动流程，或在应用页面中提供启用按钮。`on-uninstall` 是已确认可用的卸载清理入口。

## 3. AllPlay 应用（`allplay`）

### 安装/启动

- 包内携带已为 2026.26.300.12 构建的 `allplay-tesla-deploy.tar.gz`。
- `service/run`：保持 L4 伴生服务心跳。首次 L4 安装时只做启动门控，写入“等待首次启动”状态，不自动部署或启动 AllPlay、不重启 QtCar、不启用 OTA 拦截。用户手动启动成功后记录 `user-started`；之后伴生服务启动时，只有在未记录 `user-stopped` 且 `VAPI_shiftState=P`、`VAPI_vehicleSpeed=0` 检查通过时才自动启动。
- `backend/helper.sh`：实现 `on-stop`、`on-uninstall`、`status` 等。
- WebApp 控制页：显示服务状态、启动/停止/重启、查看日志、CarPlay 配对说明。

### 卸载

- `on-uninstall`：停止 AllPlay 进程、卸载启动项、清理部署文件和临时状态。
- 不修改车机只读 rootfs；所有改动可回滚。

### 待验证

- PlaidBox L4 伴生服务的启动/重启行为。
- 重启后的恢复方式及 `/tmp` 清理后的重新解包。
- AllPlay 与 PlaidBox AppArmor 的交互。

## 4. SZK 车机补丁管理器（`szk-patches` 0.2.0）

### 应用形态

一个 L4 WebApp 管理器，包含：

- Web 控制页：每个功能一行，真实状态、依赖限制、开关、应用、回滚，以及手动确认的 B/C 区记录恢复。
- `backend/helper.sh` / `backend/szkctl.sh`：接收功能 ID，准备本地运行时并在车机以 root 调管理器。
- `backend/szk_manager.py`：状态映射、依赖/顺序保护、同步测试接口和后台 job 队列。
- `backend/local_backend.py`：加载打包的 SZK 引擎并调用真实模块；只使用本地 `/bin/sh -c`，无 SSH/SCP/Tailscale。
- 打包引擎：`runtime/szk/` 下的 `mcu_mod.py`、`car_patch.py`、`tesla_groups.py`、`eap_mod.py`、`sr_enhance.py`、`lane_smooth_data.py`、`trs_state.py` 和修正后的 `restore.py`；`payload/szk-python.tar.gz` 是 CPython 3.11.18 运行时。
- `service/run`：只写心跳并预热解包运行时；不自动恢复补丁。`service/stop` 不自动回滚。

### 执行与超时

PlaidBox 的 helper 调用有约 12 秒上限。`szkctl.sh` 首次解包运行时在后台进行；写操作（`apply`、`revert`、`subswitch-*`、`restore confirm`）由 `szk_manager.py` 写入 `$DATA_DIR/job.json` 并启动脱离会话的后台 worker，helper 立即返回 accepted/job。UI 轮询真实状态；操作进行中返回上一份状态缓存并禁用按钮，worker 完成后重新读取车机状态。同一时间只允许一个 SZK 操作。

运行时只解包到 `/opt/games/usr/appstore/var/tesla-plaidbox.szk-patches/runtime/`，不修改 `/usr` 或 `/home` 的引擎文件。SZK 功能状态仍记录在 `/home/tesla/.trs_state.json`。

### 功能与依赖

- 独立 B/C 区：`vent`、`otahide`、`fsd`、`drivemodes30012`、`theater30012`、`summon30012`、`sr`（side 2）、`noelon`。
- EAP/A 前置：`mcu`、`live`、`webcam_full`、`noflash` 应用前要求实际 `libQtCarUtils` 哈希等于 AMD 300.12 已打补丁哈希；EAP 变更前需先回滚这些 A 区功能。
- 共享副本保护：`mcu` 与 `webcam_full` 存在依赖顺序（先 mcu，再 webcam_full）；`mcu` 应用前要求 `webcam_full` 未启用；`mcu` 回滚前要求 `webcam_full` 与 `noflash` 未启用。
- `webcam_full` 回滚使用参考实现的整体清理，会联动移除 `mcu`/`live`；回滚前要求 `noflash` 未启用，UI 和返回结果会明确显示联动范围。
- `live` 在 `mcu` 启用时由 `mcu` 管理，不能独立开关。
- 只支持 `2026.26.300.12` AMD；其他构建在状态中锁定写入与回滚。

### 恢复策略

- 自动重启恢复固定关闭；服务启动不调用 `restore.py`。
- `recorded_enabled` 来自 `/home/tesla/.trs_state.json`，与真实状态分别显示。重启后可手动 `restore confirm`，只恢复记录的 B/C 区安全功能。
- EAP 与 A 区由 `manual_restore_safe=false` 排除，不进入自动或批量恢复，必须逐项确认应用。
- 打包的 `restore.py` 已移除“EAP 最终保持”并改用 `eap_mod.apply(do_autostart=False)`；只读参考 `reference/szk/szk-mac/restore.py` 仍保留旧步骤，但管理器不调用参考文件。
- EAP 功能的应用会先移除旧的 `fixip.sh` EAP 自启动钩子，避免绕过管理器。
- `on-uninstall` 只删除管理器数据目录（含解包运行时）；不自动回滚车辆补丁，也不改 `.trs_state.json`。卸载前必须逐项回滚。

## 5. 发布与测试

1. 生成 `.tpkg.tar.gz`，计算 SHA-256，写入使用 GitHub Pages 基址 `https://keh4l.github.io/Tesla-PlaidBox-App` 的 `source/index.json`。
2. 按 [首轮验证流程与签名发布方案](first-run-and-signing.md) 用离线 ECDSA P-256 密钥签名，生成 `source/index.json.sig`；提交包、图标、索引和签名。
3. `.github/workflows/pages.yml` 运行测试、校验文件/哈希/签名并部署 `source/`；在车机 PlaidBox 添加在线 `index.json` URL。
4. 测试安装、首次启动门控、启动/停止/卸载、重启恢复，以及 1.0.0 → 1.0.1 在线升级。签名源按包请求的 L4 安装；未签名调试源默认 L1，需要手动选择 L4。
5. 测试失败路径：资源缺失、服务崩溃、卸载时补丁已不在挂载、重启后状态缺失。
6. 通过后才把 SZK 功能集合加入默认清单。
