# SZK 补丁管理器（0.2.3）

- app_id：`tesla-plaidbox.szk-patches`
- 版本：`0.2.3`
- 权限：L4
- 运行方式：车机本地 root（`SZ_LOCAL=1`），不经过 Mac SSH/Tailscale

## 已实现

- `runtime/szk/`：打包 SZK 核心引擎（`mcu_mod.py`、`car_patch.py`、`tesla_groups.py`、`eap_mod.py`、`sr_enhance.py`、`lane_smooth_data.py`、`trs_state.py`、`restore.py`、`catalog.tsv`）。
- `payload/szk-python.tar.gz`：参考 CPython 3.11.18 Linux 运行时，构建时从 `reference/szk/runtime/` 打入并校验 SHA-256。
- `backend/szkctl.sh`：校验 `payload.sha256`，首次需要时在后台解包到本应用数据目录；运行时准备期间 status 返回 `runtime_preparing`，UI 自动重试。准备完成后把 `szk_manager.py`、`local_backend.py`、打包引擎模块、`catalog.tsv` 和 `features.json` 复制到 `$DATA_DIR/engine/`，导出 `SZ_LOCAL=1` 后从该副本运行。
- `backend/szk_manager.py`：按功能 ID 查询真实状态，校验依赖/共享副本顺序，调用应用/回滚动作；写操作进入后台 job 队列，helper 立即返回，UI 轮询真实状态，避免 PlaidBox 12 秒 helper 超时。默认关闭自动恢复；手动 `restore confirm` 只恢复记录的 B/C 区功能，排除 EAP/A 区。`status_duration_ms` 和 `status_timing` 记录分模块耗时与 12 秒预算。
- `backend/local_backend.py`：在本机调用打包引擎。打包的 `mcu_mod.py` 已移除 SSH 密钥和远端分支：`ssh()` 只有本地 `/bin/sh -c` 路径，`SZ_LOCAL!=1` 时直接失败；`pull_bin()` 不再使用 SCP。挡位/车速通过 `/usr/local/bin/lv` 读取仅作为 `parking_gate` 诊断信息（`diagnostic_only: true`）；`lv` 缺失、返回 `<invalid>`、非 P 挡或非零速均不会阻止 apply/revert/restore/toggle。
- `http/`：按功能 ID 显示真实生效状态、回滚限制和依赖提示；开关、应用、回滚按钮按后端 `can_apply`/`can_revert` 启用；后台操作进行中自动轮询并禁用重复操作。
- `service/run`：只写心跳并预热解包本地 Python 运行时；不自动重放补丁；`service/stop` 只停止服务。

## 功能与依赖

- 独立 B/C 区：`vent`、`otahide`、`fsd`、`drivemodes30012`、`theater30012`、`summon30012`、`sr`（side 2）、`noelon`。
- EAP 与 A 区：`eap` 先于 `mcu`/`live`/`webcam_full`/`noflash`。A 区应用前要求 `libQtCarUtils` 的 `AMD30012_PATCHED_SHA` 实际匹配。
- EAP 变更（应用或回滚）前需先回滚 A 区；EAP 应用会先移除旧的 `/home/tesla/fixip.sh` EAP 自启动钩子，并调用 `eap_mod.apply(do_autostart=False)`。
- `mcu` 包含 `live`。`mcu` 应用前要求 `webcam_full` 未启用；`mcu` 回滚前要求 `webcam_full` 和 `noflash` 未启用。
- `webcam_full` 回滚会按参考实现清理共享的 QtCarServer/GUI 副本，从而联动回滚 `mcu`/`live`；UI 在确认框中提示联动。该回滚前要求 `noflash` 未启用。
- `noelon` 仍保留 `hermes-livestream`，手动恢复顺序排在最后。
- 兼容 `2026.26.300`–`2026.26.300.12` 的 INFOZ AMD 包；写入仍由 `build_profile=amd30012` 保护，其他构建状态为不可写。

## 重启恢复与安全边界

- 自动重启恢复固定关闭。`/home/tesla/.trs_state.json` 仍记录启用集合，但服务启动不调用 `restore.py`。
- 状态里同时给出实际生效状态和 `recorded_enabled`；重启后未恢复的 B/C 区可作为 `manual_restore_candidates`，需要用户确认后执行 `restore confirm`。
- EAP 与 A 区（`mcu`、`live`、`webcam_full`、`noflash`）不自动恢复，也不在批量恢复中启用；必须逐项确认应用。
- 打包的 `restore.py` 已修正：移除“EAP 最终保持”步骤，EAP 调用改为 `do_autostart=False`，并明确不由管理器自动调用。只读 `reference/szk/szk-mac/restore.py` 仍保留旧步骤，未被接入。
- 卸载策略：不自动回滚已应用补丁，也不删除或修改 SZK 补丁、挂载和 `/home/tesla/.trs_state.json`；卸载前必须逐项回滚。
- `on-uninstall` 无活动 job 时清理本管理器数据目录（含解包运行时和引擎副本）；有活动 job 时在 8 秒内保留 DATA_DIR，写入 `uninstall.json`（`active_job_preserved`），禁止新 job；当前 worker 在开始前及功能间安全边界检查标记，退出后记录 `worker_exited` / `canceled_by_uninstall`。
- 重装/升级启动清理：`service/run` 的 `__bootstrap` 调用 `__startup`，在 queue lock 下检查 `uninstall.json`、`job.json` 和 worker PID；仅当 marker 为 `worker_exited` 且无活动 worker 时清理 marker 和旧 job 状态并写 `startup.json`，其余活动/未知状态保留 blocker。
- 初始化目录和运行时解包只写本应用数据目录，不执行补丁动作；操作前请在安全停车条件下自行确认风险。

## 本地测试边界

`bash scripts/test-local.sh` 中的 SZK 测试使用临时根目录、内存假后端和伪造 `lv` 命令验证流程、依赖顺序、恢复策略、挡位/车速仅诊断不阻断（含 `<invalid>`、非 P、非零速）、活动 job 卸载竞争及 DATA_DIR 引擎副本独立性；只对打包引擎的无害 `SZ_LOCAL=1 /bin/sh -c 'printf ...'` 分支做了本地执行测试。没有连接车机，没有执行真实 `apply`/`revert`、服务重启、挂载/DataValue 写入或实车验证。

## 构建

```sh
bash scripts/build-app.sh szk-patches
bash scripts/sign-index.sh sign --key-file "$HOME/.config/tesla-plaidbox-app/index-signing-key.pem"
python3 scripts/verify_source.py source --require-signature
bash scripts/test-local.sh
```
