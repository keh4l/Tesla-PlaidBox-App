# 状态与交接（2027-01-01）

> 新会话先读这份，再读 `reference/incident-2027-01-01.md`。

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

- PlaidBox 自定义商店源尚未实现；当前仓库是骨架。
- AllPlay / SZK 管理器应用包尚未实现。
- SZK 的完整自动恢复仍需重新设计/验证，不能直接照搬旧流程。
- 手机端实时摄像头 App 补丁未做（车机侧能力开关属于 SZK 范畴，当前不默认启用）。
- `noelon` 会禁用 16 个后台服务并封堵 odin 远程执行；未参与最后的选配集合。
