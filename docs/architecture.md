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

## 4. SZK 车机补丁管理器（`szk-patches` 0.2.2）

### 应用形态

一个 L4 WebApp 管理器承载 13 个功能，不拆成多个应用：

- Web 控制页：每个功能一行，真实状态、依赖限制、开关、应用、回滚，以及手动确认的 B/C 区记录恢复。
- `backend/helper.sh` / `backend/szkctl.sh`：接收功能 ID，准备本地运行时并在车机以 root 调管理器。
- `backend/szk_manager.py`：状态映射、依赖/顺序保护、后台 job 队列、卸载标记和安全边界处理。
- `backend/local_backend.py`：加载打包的 SZK 引擎并调用真实模块；只使用本地 `/bin/sh -c`，无 SSH/SCP/Tailscale；写入前执行 P 挡+零速门控。
- 打包引擎：`runtime/szk/` 下的 `mcu_mod.py`、`car_patch.py`、`tesla_groups.py`、`eap_mod.py`、`sr_enhance.py`、`lane_smooth_data.py`、`trs_state.py` 和修正后的 `restore.py`；`payload/szk-python.tar.gz` 是 CPython 3.11.18 运行时。
- `service/run`：只写心跳并预热解包运行时；不自动恢复补丁。`service/stop` 不自动回滚。

### 写入硬门控

`apply`、`restore`、`revert`（以及经由它们实现的 toggle）在管理器/后端层强制检查：

- `/usr/local/bin/lv VAPI_shiftState` 解析结果必须为 `P`；
- `/usr/local/bin/lv VAPI_vehicleSpeed` 解析结果必须为零（`0`、`0.0`、`0.000` 等，兼容正负零）；
- 读取采用直接 argv 调用，兼容单/双引号、CR/LF 和空白；`lv` 缺失、超时、退出码非零、空输出、格式无效、非 P 或非零速均 fail-closed；
- 失败返回 `code: park_required`、`parking_gate.reason_code`、挡位/速度和中文原因；该检查在调用任何会改补丁/重启 QtCar 服务的引擎代码之前执行，UI 的 Ready + P 提示不替代它；
- 本阶段不实现“非 P 挡紧急回滚”；`revert` 同样默认受门控。

### 执行与超时

PlaidBox 的 helper 调用有约 12 秒上限。`szkctl.sh` 首次解包运行时在后台进行；写操作（`apply`、`revert`、`subswitch-*`、`restore confirm`）由 `szk_manager.py` 写入 `$DATA_DIR/job.json` 并启动脱离会话的后台 worker，helper 立即返回 accepted/job。UI 轮询真实状态；操作进行中返回上一份状态缓存并禁用按钮，worker 完成后重新读取车机状态。同一时间只允许一个 SZK 操作。

`status` 仍为同步实现（本轮不改成异步/cache）。响应包含 `status_duration_ms`、`status_timing`（管理器/后端快照、分模块毫秒、12 秒预算、near/over 标志），`_cached_status` 另写 `$DATA_DIR/status-timing.json`。这些耗时包含引擎状态查询，不包含 HTTP/bridge 开销，需在车机实测；若接近或超过 12 秒先汇报再决定是否改异步/cache。

### 卸载与活动 job 竞争

- 卸载策略：**卸载管理器不自动回滚已应用 SZK 补丁，也不修改 `/home/tesla/.trs_state.json`；卸载前必须逐项回滚。**
- PlaidBox 的 `on-uninstall` 调用有 8 秒上限且忽略退出码，随后会删除应用目录。因此返回 busy 不能作为唯一保护。
- 管理器、`local_backend.py`、引擎模块、`catalog.tsv` 和 `features.json` 会复制到 `$DATA_DIR/engine/`，worker 从 DATA_DIR 副本执行；卸载后应用目录被删除时 worker 仍能加载所需模块，但不会继续启动新的写入。
- `on-uninstall` 与 job 队列共用锁：无活动 job 时清理 DATA_DIR（结果 `idle_cleaned`）；有活动 job 时保留 DATA_DIR 并写入 `uninstall.json`（`active_job_preserved`），随后 worker 在开始前或功能之间的安全边界检查标记并退出，更新为 `worker_exited`，job 状态可为 `canceled_by_uninstall` 或已完成当前单功能后的正常终态。所有新 job 在标记存在时返回 `uninstall_pending`。
- 重装/升级启动清理：`service/run` 调用的 `__bootstrap` 在运行时与引擎副本就绪后运行 `szk_manager.py __startup`，在 queue lock 下检查 `uninstall.json`、`job.json` 和 worker PID。仅当 marker 为 `worker_exited` 且没有活动 worker 时，删除 marker 和旧 job 状态并写 `startup.json`，新操作恢复；`active_job_preserved`、worker 仍活动或 marker 状态未知时保留 blocker。
- 状态/动作返回 `uninstall_pending`、`uninstall_state` 等字段；`on-uninstall` 响应含 `remove_data_dir`、`data_preserved`、`patches_untouched`。没有自动回滚路径。

### 功能与依赖

- 独立 B/C 区：`vent`、`otahide`、`fsd`、`drivemodes30012`、`theater30012`、`summon30012`、`sr`（side 2）、`noelon`。
- EAP/A 前置：`mcu`、`live`、`webcam_full`、`noflash` 应用前要求实际 `libQtCarUtils` 哈希等于 AMD 300.12 已打补丁哈希；EAP 变更前需先回滚这些 A 区功能。
- 共享副本保护：`mcu` 与 `webcam_full` 存在依赖顺序；`mcu` 应用前要求 `webcam_full` 未启用；`mcu` 回滚前要求 `webcam_full` 与 `noflash` 未启用。
- `webcam_full` 回滚使用参考实现的整体清理，会联动移除 `mcu`/`live`；回滚前要求 `noflash` 未启用，UI 和返回结果会明确显示联动范围。
- `live` 在 `mcu` 启用时由 `mcu` 管理，不能独立开关。
- 兼容 `2026.26.300`–`2026.26.300.12` 的 INFOZ AMD；SZK 写入仍由 `build_profile=amd30012` 锁定，该车实际库尺寸已确认匹配。

### 恢复策略

- 自动重启恢复固定关闭；服务启动不调用 `restore.py`。
- `recorded_enabled` 来自 `/home/tesla/.trs_state.json`，与真实状态分别显示。重启后可手动 `restore confirm`，只恢复记录的 B/C 区安全功能。
- EAP 与 A 区由 `manual_restore_safe=false` 排除，不进入自动或批量恢复，必须逐项确认应用。
- 打包的 `restore.py` 已移除“EAP 最终保持”并改用 `eap_mod.apply(do_autostart=False)`；只读参考 `reference/szk/szk-mac/restore.py` 仍保留旧步骤，但管理器不调用参考文件。
- EAP 功能的应用会先移除旧的 `fixip.sh` EAP 自启动钩子，避免绕过管理器。
- 所有实车功能验证仍未完成；特别要避免直接重放完整 SZK 流程，历史上曾出现主驾占用检测异常。

## 5. 发布与测试

1. 生成 `.tpkg.tar.gz`，计算 SHA-256，写入使用 GitHub Pages 基址 `https://keh4l.github.io/Tesla-PlaidBox-App` 的 `source/index.json`。
2. 按 [首轮验证流程与签名发布方案](first-run-and-signing.md) 用离线 ECDSA P-256 密钥签名，生成 `source/index.json.sig`；提交包、图标、索引和签名。
3. `.github/workflows/pages.yml` 运行测试、校验文件/哈希/签名并部署 `source/`；在车机 PlaidBox 添加在线 `index.json` URL。
4. 测试安装、首次启动门控、启动/停止/卸载、重启恢复，以及 1.0.0 → 1.0.1 在线升级。签名源按包请求的 L4 安装；未签名调试源默认 L1，需要手动选择 L4。
5. 测试失败路径：资源缺失、服务崩溃、卸载时补丁已不在挂载、重启后状态缺失。
6. 通过后才把 SZK 功能集合加入默认清单。
