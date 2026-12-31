# 参考资料索引

这些资料从 2027-01-01 的实车工作环境复制而来，供本仓库的 PlaidBox 应用开发使用。原始备份位于：

`/Users/keh4l/Documents/Github/t2can-universal-unlock/tesla-backup-2027-01-01/`

## PlaidBox 2.9.9

`reference/plaidbox/appstore/` 是从 PlaidBox 离线安装包解出的应用商店程序：

- `bin/appstore-ctl.sh`：商店控制器/安装器，**最重要的参考文件**。
- `releases/2.9.9/bin/appstore-ctl.sh`：同版本发布副本。
- `builtin/index.json`、`releases/2.9.9/builtin/index.json`：`tesla-appstore-index/v2` 索引示例，含包字段、权限和兼容性。
- `webapps/appstore.hub/`：Store 自己的 WebApp 清单、配置和页面。
- `bin/plaidbox-statusbar` 等：L4/状态栏伴生服务实现参考。

重点阅读 `appstore-ctl.sh` 中的：

- `cmd_source_add` / `cmd_sources_json` / `sync_one_source`：自定义源和验签。
- `install_extracted_pkg`、`cmd_app_install`、`cmd_app_remove`：包安装/卸载与 `on-stop`、`on-uninstall` 生命周期。
- `sync_one_switch` / `cmd_switch_*`：`switch-status`、`switch-toggle` 与子开关接口。
- `permission_level` / `permissions`：L4 应用可申请 `host.root_exec`、`host.companion_service`。

## AllPlay / CarPlay

`reference/allplay/`：

- `allplay-tesla-deploy.tar.gz`：已为 Tesla **2026.26.300.12** 构建并验证过的 AllPlay 部署包，可直接作为商店应用资源。
- `allplay-tesla-src.tar.gz`：`XiaoMiku01/allplay-tesla` 源码（commit `37a2c252d840e28352871c3efb234a0bc4ae3c9b`，已剔除 `.git`）。
- `build-inputs/`：FFmpeg 6.1.5 源码与 Qt 4.8.7 头文件 `.deb`，用于重新编译。
- `patches/allplay-build-ffmpeg-lrintf.patch`：为 Ubuntu 24.04/glibc 2.39 修 FFmpeg `lrintf` 冲突的补丁。
- 构建 profile：`2026.26.300.12`；运行时目录 `/tmp/allplay-tesla`；启动脚本 `restart_media.sh`。
- AllPlay 安装后由 `bin/allplay-rootd` 注入 QtCar 启动栏并管理 MFi/蓝牙；CarPlay 需要车机 Ready + P 挡。

## SZK 车机补丁

`reference/szk/`：

- `szk-mac/`：当前适配本车和 Tailscale SSH 的 SZK 脚本副本（含 `restore.py`、`mcu_mod.py`、`eap_mod.py`、`car_patch.py`、`sr_enhance.py` 等）。
- `szk-tesla-rootssh-src.tar.gz`：上游源码（commit `d245ffa3c4b3b395f732d6e194a021d7c473e70f`）。
- `szk-mac.tar.gz`：便于直接塞进 U 盘 payload 的打包。
- `runtime/szk-python.tar.gz`：CPython 3.11.18 x86_64 `install_only` 运行时（解包后约 100 MB），供车机本地执行重放。
- `trs_state_full.json`：之前记录的全量 SZK 状态（未包含后来用户选择的精简集合；仅供参考）。
- `szk-local-adaptations.diff`：相对上游的本地改动汇总。

**必须先读** `reference/incident-2027-01-01.md`：其中有 2027-01-01 的故障记录、已排除的项、主驾检测异常的现象和 USB agent 的两个 bug。不要把现有 SZK 全量自动恢复直接当成稳定实现。

## USB 构建参考

`reference/usb/`：

- `full/usb_lvm_tool.py`：带 SZK 自动恢复、Python 运行时、屏幕弹窗、agent cgroup 迁移和状态注入的 LVM USB 构建工具版本。
- `clean/usb_lvm_tool.py`：仅 PlaidBox+AllPlay 的安全版工具。
- 构建所需的 PlaidBox 离线资产、LVM 基础镜像等不在此目录，原件在 `tesla-backup-2027-01-01` 的 `build/` 与 `images/` 目录。新会话若只做 PlaidBox 应用商店打包，可先忽略 USB 构建部分。

## 其它

- `reference/backup-README-2027-01-01.md`：完整备份目录的说明（含 U 盘镜像哈希、恢复流程、已知限制）。
- `docs/status.md`：截至本仓库创建时的车辆/验证状态。
- `docs/architecture.md`：PlaidBox 应用形态与实现计划。
- `docs/feature-catalog.md`：SZK 功能 ID、说明与依赖。
