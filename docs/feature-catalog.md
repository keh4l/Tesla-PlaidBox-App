# SZK 功能清单（2026.26.300–2026.26.300.12 AMD）

从 `reference/szk/szk-mac/car_patch.py`、`tesla_groups.py`、`mcu_mod.py`、`sr_enhance.py`、`eap_mod.py` 整理。`theater` / `drivemodes` / `summon` 的 200.11 基础组在 300.12 上跳过，使用带 `30012` 的版本。

| ID | 功能 | 说明 / 依赖 |
|---|---|---|
| `vent` | 副驾出风关闭 / 车辆欢迎动画 | `VehicleUtils::supportsVentShutoff`、`supportsVehicleIntro` 恒 true |
| `otahide` | 关闭 OTA / 屏蔽更新弹窗与状态栏图标 | 4 处；`canUpdate` 恒 0 等 |
| `fsd` | FSD 控制权 / FSD 全能力放开 | 12 个判定，GUI+VAPI 共 24 处 |
| `drivemodes30012` | 牵引力控制、加速模式、TLSSC、自动换挡、AP 限速、USS 十区 | 26 处；AP/USS 为候选入口 |
| `theater30012` | 剧场、全档视频、挡内全屏、Boombox | 4 处；原 9 处内部 Boombox 站点未逐点适配 |
| `summon30012` | 智能召唤距离 10000 m | Travel/Proximity 两处 float |
| `sr`（side 2） | SR 显示增强 + 路口鸟瞰 | libApVizGodot + zip 改写；需要构建匹配 |
| `noelon` | 禁用 16 个后台服务 + 封堵 odin 远程执行 | 保留 `hermes-livestream`；与 `mcu`/`live`/`webcam_full`/`noflash` 不构成冲突，建议单独验证 |
| `eap` | EAP 无模块（AMD 300.12） | 全局 `libQtCarUtils` restartProcess 补丁 + keepalive + `VAPI_autopilot=Enhanced`；A 区摄像头依赖它 |
| `mcu`（含 `live`） | A 区远程摄像头/哨兵回放 + 实时哨兵 | QtCarServer/GUI 摄像头入口 + `hermes-livestream` + DV 开关 |
| `webcam_full` | 摄像头能力全放开（实时/自拍/拍照/哨兵预览） | 三个库的 10 个能力函数 + GUI 开关；需 `eap`（或 base summon 保护） |
| `noflash` | 开摄像头不闪灯 | QtCarServer `WebcamCommandHandler::headlightTimerTick` 入口短路 |
| `live` | 仅实时哨兵（不选 `mcu` 时单独用） | `mcu` 已包含，一般无需单列 |

## 状态键

`/home/tesla/.trs_state.json` 保存已启用功能（由 `trs_state.py`/管理器读取，旧 `restore.py` 也能读但不会被自动调用）；示例（历史全量状态）：

```json
{"groups":["vent","otahide","fsd","drivemodes30012","theater30012","summon30012","noelon"],"sr":2,"eap":1,"live":1,"mcu":1,"webcam_full":1,"noflash":1}
```

用户最后选择的集合：

```json
{"groups":["vent","otahide","drivemodes30012","summon30012"],"eap":1,"live":1,"mcu":1,"webcam_full":1,"noflash":1}
```

## 相关命令（0.2.2 管理器）

优先通过管理器控制页操作。helper 位于已安装应用的 `backend/helper.sh`，写操作会进入后台队列并由 UI 轮询真实状态：

```sh
APP=/opt/games/usr/appstore/webapps/tesla-plaidbox.szk-patches
bash "$APP/backend/helper.sh" status
bash "$APP/backend/helper.sh" switch-status vent
bash "$APP/backend/helper.sh" "apply vent"
bash "$APP/backend/helper.sh" "revert vent"
bash "$APP/backend/helper.sh" "restore confirm"
```

`restore confirm` 只恢复记录中的 B/C 区，EAP 与 A 区不自动恢复。apply/restore/revert 均由后端读取 `/usr/local/bin/lv` 强制校验 P 挡与零速；真实应用/回滚必须在车机 Ready + P 挡并逐项确认后执行。卸载管理器不自动回滚补丁，卸载前需逐项回滚。当前没有连接车机。

完整故障经验和回滚注意见 `reference/incident-2027-01-01.md`。
