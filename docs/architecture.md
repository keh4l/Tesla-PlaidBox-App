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

- `webapp.json`：PlaidBox WebApp 入口、窗口属性、允许的 URL 与图标。
- `config`：Chromium 实例配置，例如启动 URL、实例 ID、缓存与网络 profile。
- `backend/helper.sh`：L4 伴生控制脚本。PlaidBox 会以 root 调用，支持的入口包括：
  - `statusbar-<action>`
  - `switch-status` / `switch-toggle`
  - `subswitch-<action> <sub_id>`
  - `on-stop` / `on-uninstall`
- `service/run`：L4 伴生服务主进程；PlaidBox 管理进程和 PID。

> 未发现通用的 `on-install` 钩子。要让“商店安装”直接启用 native 功能，使用伴生服务启动流程，或在应用页面中提供启用按钮。`on-uninstall` 是已确认可用的卸载清理入口。

## 3. AllPlay 应用（`allplay`）

### 安装/启动

- 包内携带已为 2026.26.300.12 构建的 `allplay-tesla-deploy.tar.gz`。
- `service/run`：解包到持久位置后启动 AllPlay（或调用现成的启动脚本），并保持前台。
- `backend/helper.sh`：实现 `on-stop`、`on-uninstall`、`status` 等。
- WebApp 控制页：显示服务状态、启动/停止/重启、查看日志、CarPlay 配对说明。

### 卸载

- `on-uninstall`：停止 AllPlay 进程、卸载启动项、清理部署文件和临时状态。
- 不修改车机只读 rootfs；所有改动可回滚。

### 待验证

- PlaidBox L4 伴生服务的启动/重启行为。
- 重启后的恢复方式及 `/tmp` 清理后的重新解包。
- AllPlay 与 PlaidBox AppArmor 的交互。

## 4. SZK 车机补丁管理器（`szk-patches`）

### 应用形态

一个 L4 WebApp 管理器，包含：

- Web 控制页：每个功能一行，开关、应用/回滚状态、日志和错误信息。
- `backend/helper.sh`：调用打包的 SZK Python 脚本，执行状态查询、应用、回滚。
- `service/run`：保存“用户启用的功能集合”，在服务启动/重启后按需恢复；处理补丁的运行时生命周期。
- `on-uninstall`：回滚全部已启用功能并清理状态。

### 开关与状态

使用 PlaidBox 的开关接口（`switch-status` / `switch-toggle` / 子开关）或管理器 Web 页面的 API；每个 SZK 组对应一个开关。建议的组：

- `vent`
- `otahide`
- `fsd`
- `drivemodes30012`
- `theater30012`
- `summon30012`
- `sr`（side 2）
- `eap`
- `mcu`（含 `live`）
- `webcam_full`
- `noflash`
- `noelon`

### 运行时与恢复

- SZK 补丁是内存 bind-mount/运行时 DataValue，重启消失。
- 管理器需要保存启用集合；启动后重放并校验。
- 顺序必须按已验证的依赖关系处理：
  - `EAP` 的 Utils 保护需在 A 区摄像头前后按可用顺序安排（已确认 A 区预检依赖该保护）。
  - `noelon` 必须放在 A 区之后。
  - 避免在服务重启后不恰当地再次写 `VAPI_autopilot`；该时序与之前的驾驶员占用检测异常有关，需专项测试。
- 启动后通过车机原生弹窗或 AllPlay 状态页给出成功/失败提示，避免依赖电脑读取回执。

## 5. 发布与测试

1. 生成 `.tpkg.tar.gz`，计算 SHA-256，写入源 `index.json`。
2. 用本地 HTTP 服务或 GitHub Pages 托管源；在车机 PlaidBox 添加自定义源。
3. 测试安装、启动、停止、卸载、重启恢复。
4. 测试失败路径：资源缺失、服务崩溃、卸载时补丁已不在挂载、重启后状态缺失。
5. 通过后才把 SZK 功能集合加入默认清单。
