# AllPlay 应用包

- app_id：`tesla-plaidbox.allplay`
- 版本：`1.0.4`
- 权限：L4（`host.root_exec`、`host.companion_service` 等）
- 目标：Tesla INFOZ AMD `2026.26.300`–`2026.26.300.12`、PlaidBox 2.9.9

## 包内容

- `http/`：控制页。采用接近原版 AllPlay 的简洁布局：顶部状态卡与一键启动，开关式的 CarPlay 蓝牙、Wi‑Fi 热点、屏蔽 OTA 更新、共享 SIM 流量，首次配对步骤；运行详情、PID 与日志折叠在“运行详情与日志”中。启动/重启/停止与开关操作直接执行，无确认弹窗。
- `backend/helper.sh`：PlaidBox helper 入口，同时支持 PlaidBox 的直接位置参数和 bridge 的单字符串 `helper_args`。
- `backend/allplayctl.sh`：状态机、部署校验、异步 worker、日志读取、卸载清理。
- `service/run`：L4 伴生服务；安装后只执行首次启动门控并保持心跳，不直接启动 AllPlay。
- `service/stop`：故意为空操作。`stop_service_one()` 已经先调用 `helper.sh on-stop`，避免升级时重复排队停止导致新旧实例竞争。
- `payload/allplay-tesla-deploy.tar.gz`：构建时从 `reference/allplay/` 复制并校验 SHA-256 的 300.12 部署包。
- `payload.sha256`：上述部署包的固定哈希，运行时再次校验。

## 生命周期

- **首次 L4 安装**：PlaidBox 安装应用后只启动 L4 `service/run` 并写心跳。`__service-boot` 发现尚无 `user-started` 标记时返回 `awaiting_user_start`，**不调用部署/启动脚本，不重启 QtCar，也不启用 OTA 拦截**；控制页显示“等待首次启动”。
- **启动/重启**：控制页通过 bridge 调 `helper.sh start` / `restart`。1.0.2 起不再读取 `VAPI_shiftState`/`VAPI_vehicleSpeed`，`lv` 返回 `<invalid>`、非 P 挡或非零速均不会阻止启动/重启。用户手动启动成功后写入 `user-started` 标记；此后伴生服务重启时，只要未写入 `user-stopped` 就会自动启动。`restart_media.sh` 会注册 AllPlay runit 服务并重启 QtCar 界面；rootd 启动后按上游默认启用 OTA 任务拦截（`va-block`）。
- **停止**：控制页调 `helper.sh stop`，写入用户停止标记并调度 worker；此后开机时伴生服务也不会自动启动 AllPlay，直到用户点“启动”。停止 worker 会先向运行中的 rootd 请求 `va-block off`，让它恢复 `/etc/hosts` 与默认启用的 OTA 任务拦截（可能需要重启 odin-engine），确认状态后再停止 runit 服务。
- **PlaidBox 停用/升级**：`helper.sh on-stop` 调度一次性停止，不写用户停止标记；升级时新的 `service/run` 启动会等待该停止完成。
- **卸载**：`helper.sh on-uninstall` 立即返回，由复制到 `/run/allplay-manager/` 的清理 worker 停掉 AllPlay、恢复 runit 链接、卸载 AllPlay 的 QtCar 覆盖挂载并删除 `/tmp/allplay-tesla`、`/run/allplay-tesla`、相关 `/run/allplay*` 运行时和本应用数据。停止失败时不执行破坏性删除。
- **使用提醒**：控制页建议在车辆 Ready + P 挡下操作，但不再因此阻止启动/重启/停止；上游蓝牙切换仍要求 Ready + P 挡。
- **蓝牙/热点/高级开关**：只通过 `allplay-rootd --request ... on|off` 发请求（`bluetooth`、`hotspot`、`va-block`、`sim-share`），不直接写 DataValue。需要 AllPlay 正在运行；蓝牙切换需要车辆 Ready + P 挡。状态从 `/run/allplay-rootd.state` 读取。

所有代码只写 `/tmp/allplay-tesla`、`/run/*`、PlaidBox 应用目录，以及 root 自有的管理器状态目录 `/opt/games/usr/appstore/var/tesla-plaidbox.allplay`；不占用 Chromium 的 `/opt/games/var/WebApp.<app_id>` profile 目录，也不替换只读 rootfs 文件。

## 已知限制 / 实车未验证项

- 全部本地测试使用临时根目录和伪造的 `sv`、`umount` 与部署归档；上游 `restart_media.sh` 在车机上的行为、PlaidBox cgroup/AppArmor 约束和 UI 实际渲染尚未实车验证。
- 启动/重启不再检查挡位、车速或 Ready；请自行确保在安全停车条件下操作。
- 卸载不会自行重启 QtCar。已注入内存的 AllPlay 启动项会保留到下一次 QtCar 或车机重启；XPin 例外同样是运行时状态，重启后清除。
- 停止流程会请求 rootd 恢复 hosts/OTA 任务拦截，但若 rootd 已异常退化或上游服务关闭时未能卸载某个自身 bind mount，清理不会强制猜测卸载其他系统目标；这类残留需要车机重启清除。异常路径未实车验证。
- 如果上游 `restart_media.sh` 失败，控制页显示错误并可查看日志；不会自动重试或修改车机其他服务。
- 当前在线源已签名，商店会按包请求的 L4 安装；只有未签名调试源会被默认降为 L1，需要手动选择或调整为 L4。宿主机 helper/bridge 与伴生服务需要 L4。

## 构建与测试

```sh
bash scripts/build-app.sh allplay
bash scripts/test-local.sh
```

测试覆盖包结构、索引、payload 哈希、L4 文件、首次安装不自动启动、非 P/非零速/`<invalid>` 不阻断启动与重启、用户停止标记、自动启动条件、bridge 单字符串参数和卸载清理。

## 实车测试（需要单独确认后执行）

在获得明确同意前不要执行以下操作：

1. 在 PlaidBox 软件源中添加在线地址 `https://keh4l.github.io/Tesla-PlaidBox-App/index.json`，确认签名源同步成功、版本/哈希与线上索引一致。
2. 安装 `tesla-plaidbox.allplay`（签名源默认按包请求的 L4；未签名调试源才需手动选 L4），确认安装后只启动伴生服务并显示“等待首次启动”，AllPlay 与 QtCar 均未被自动启动或重启。
3. 在非 P 挡、非零车速或 `lv` 返回 `<invalid>` 时验证启动/重启不被阻断；再验证伴生服务重启后的自动启动条件。
4. 验证 Ready + P 挡下蓝牙/热点请求与 CarPlay 展开，以及控制页停止、重启和日志。
5. 卸载并确认进程、runit 链接、覆盖挂载和运行文件清理；安排合适的时机重启 QtCar/车机，确认启动项彻底消失。
