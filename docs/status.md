# 状态与交接（2027-01-01）

> 新会话先读这份，再读 `reference/incident-2027-01-01.md`。

## 本地实现与最近状态（2027-01-01）

- 完成 `tesla-appstore-index/v2` 构建链：`scripts/build_app.py`、`scripts/build_index.py`、`scripts/build-*.sh`；索引默认基址为 `https://keh4l.github.io/Tesla-PlaidBox-App`，生成 `source/index.json`、`source/index.json.sig` 与两个包。
- AllPlay（`tesla-plaidbox.allplay` v1.0.0）应用包已完成本地实现：Web 控制页、L4 helper、伴生 service、日志、蓝牙/热点请求、卸载清理；内置 `reference/allplay` 的 300.12 部署包并在构建/运行时双重校验。
- AllPlay 首次 L4 安装不会自动启动：控制页显示“等待首次启动”，用户手动点击启动后才写入 `user-started`。启动与重启会先检查 `VAPI_shiftState=P`、`VAPI_vehicleSpeed=0`，否则返回 `park_required`；启动/重启/停止界面均有 Ready + P 挡提醒。
- SZK 管理器（`tesla-plaidbox.szk-patches` v0.1.0）只实现 UI 与 helper 接口骨架；运行时常量禁用，**没有打包或调用任何 SZK 脚本/Python 运行时**。`apply`/`revert`/`subswitch-*` 均返回 `runtime_disabled`。
- `features.json` 已按当前 noelon 行为修正：保留 `hermes-livestream`，`mcu`/`live`/`webcam_full`/`noflash` 不再标记 noelon 冲突；所有高风险项统一标记 `requires_revalidation: true`。
- 在线发布已实际完成：`https://keh4l.github.io/Tesla-PlaidBox-App/index.json`、`index.json.sig`、包和图标均返回 HTTP 200；索引为 ECDSA P-256 签名，线上包 SHA-256 与索引一致。`.github/workflows/pages.yml` 运行测试、校验 URL/文件哈希/签名后部署 `source/`；`source/pkgs/`、`source/icons/`、索引与签名作为发布产物提交。当前仓库为公开仓库。
- 索引已用仓库外保存的 ECDSA P-256 密钥签名，公钥指纹 `00557ac77dd0191e7ac5322c4db3dd672e2470445e2a2e1de4038c2d3a836b1e`；私钥不入库。签名源按包请求的 L4 安装，未签名调试源才默认 L1 且需要手动选 L4。
- 在线源安装流程、签名说明与 1.0.0 → 1.0.1 在线升级测试方案见 `docs/first-run-and-signing.md`。
- 本地测试 `bash scripts/test-local.sh` 通过；覆盖包格式/Pages URL 索引/payload 哈希、ECDSA 签名与校验、AllPlay 首次安装不启动/P 挡门控/启停重启/用户停止/参数格式/卸载清理（临时根目录 + 伪造 `sv`/`umount`/部署包/`lv`）和 SZK 禁用契约。
- 只读预检尝试了一次 SSH 连接 `root@100.118.39.82:22`，10 秒连接超时（exit 255）；用户确认 Tailscale 节点显示 online，但 22 和 2222 都超时。按要求没有重试，第 1～6 项预检均未取得车机结果，也没有进入 A。当前车机状态仍未确认。
- 重要差异：`reference/szk/szk-mac/restore.py` 仍包含 EAP 后置保持步骤，与本文下方记录的“没有之后写 VAPI_autopilot 最终保持”不一致；因此该脚本未被封装进应用或执行。

## 车辆与基线

- Tesla INFOZ，AMD，固件 **2026.26.300.12**（`hostname infoz`，Linux 5.4.302-INFOZ x86_64）。
- Tailscale SSH：`ssh root@100.118.39.82`（车机 `tesla-car`）；2222 端口的独立 sshd 另需密钥。
- PlaidBox v2.9.9 离线方案（Bruce-Ming LVM USB）。
- AllPlay 源码 commit `37a2c252…`，按 `2026.26.300.12` 构建，部署包 `reference/allplay/allplay-tesla-deploy.tar.gz`。
- 安全的 U 盘镜像 `plaidbox-allplay-clean-30012-amd.img.gz`（仅 PlaidBox+AllPlay，清空 SZK 状态）已验证可恢复 PlaidBox、AllPlay/CarPlay；完整备份在原 `t2can-universal-unlock/tesla-backup-2027-01-01/`。

## 已验证的行为

- AllPlay/CarPlay：安全盘插盘后服务启动，`hci0`、iAP2、launcher 注入均正常；在车机底栏点 **AllPlay** 后 CarPlay 视图可展开。需要车机 Ready + P 挡做蓝牙切换。
- SZK 各功能**逐组手动应用**时，驾驶员切换、座椅、倒车影像均通过测试（曾包括 `vent`、`otahide`、`fsd`、`drivemodes30012`、`theater30012`、`summon30012`、`sr2`、`eap`、`mcu`、`webcam_full`、`noflash`、`noelon`）。
- SSH 方式运行 `restore.py --restore`（13 模块）曾通过测试。
- 全量 SZK 自动/本地重放**不稳定**：多次出现“车机不检测主驾/驾驶员切换转圈/座椅不调”，日志为 `driver_present=false`、`front_occupant_count=0`（即使人坐在主驾），倒车影像有时也异常；长按双滚轮重启后恢复。这不是单个补丁组必现的问题，疑似恢复顺序/服务重启时序导致，具体根因尚未最终查明。

## 2027-01-01 最后阶段

- 用户选择的 SZK 集合：`vent`、`otahide`、`drivemodes30012`、`summon30012`、`eap`、`mcu`、`webcam_full`、`noflash`、`live`（`mcu` 已含 `live`）。
- 之前生成的选配镜像 `f914c5ad…` 无屏幕提示；随后加入了车机原生弹窗（开始/成功/失败）和 cgroup 修复、状态注入，镜像 `cb82c1ac…` 已刷入 U 盘，但截至仓库创建尚未收到实车测试结果。
- `restore.py` 的当前顺序（见 `reference/szk/szk-mac/restore.py`）：
  - B 区各组按清单逐组应用并各自重启；
  - SR；
  - EAP；
  - A 区（mcu/live、webcam_full、noflash）；
  - noelon（如启用）；
  - **没有**之后再写 `VAPI_autopilot` 的“最终保持”步骤（该步骤与故障相关性较高）。
- U 盘 agent 的两个已确认 bug：
  1. 继承 200 MiB udev cgroup，解压 Python 时被 OOM 杀死；已加入迁移到 `/sys/fs/cgroup/memory/apps/cgroup.procs`。
  2. 完整镜像原先不写状态文件，安全盘清空状态后不会执行 SZK；已改为在 SZK 恢复前写入所选状态。
- 车机当前状态在仓库创建时**未确认**：若没有插入新镜像/没有重启，可能仍是干净状态或安全盘状态；新会话应先连车机确认 `/home/tesla/.trs_state.json` 和挂载数量。

## 已知未完成

- 自定义源、两个应用包已本地构建；尚未在车机 PlaidBox 中添源、安装、授权 L4 或卸载验证。
- SZK 管理器只有本地 UI/接口骨架；未接入运行时，未执行任何功能。
- SZK 的完整自动恢复仍需重新设计/验证，不能直接照搬旧流程。
- 手机端实时摄像头 App 补丁未做（车机侧能力开关属于 SZK 范畴，当前不默认启用）。
- `noelon` 会禁用 16 个后台服务并封堵 odin 远程执行；未参与最后的选配集合。
