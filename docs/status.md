# 状态与交接（2027-01-01）

> 新会话先读这份，再读 `reference/incident-2027-01-01.md`。

## 本地实现与最近状态（2027-01-01）

- 2027-01-02 车机兼容修复：jq 调用改为 stdin 传入（车机 AppArmor 禁止 jq 按路径读取应用文件，原导致 SZK 报「SZK 功能清单缺失或格式无效」、AllPlay 状态缺 version/phase）；SZK 打包的 Python 运行时改为在可执行的 /tmp tmpfs 解包执行（车机 /opt/games/usr 为 noexec 挂载）。AllPlay 1.0.10 / SZK 0.2.6。
- 2027-01-02 残留挂载自愈：`ensure_deployment` 在部署包哈希未变时也检测并卸载 `//deleted` 覆盖挂载。AllPlay 1.0.9。
- 2027-01-02 升级挂载修复：`unmount_overlay` 识别 tmpfs bind mount 的 root 路径与 `//deleted` 残留；`ensure_deployment` 替换 `/tmp/allplay-tesla` 前先卸载 `/usr/tesla/UI/apps`，避免删除挂载源导致 rootd 启动失败。AllPlay 1.0.9。
- 2027-01-02 原版化：AllPlay 包改为无 Dock 的 L4 组件并自动启动，直接部署/注入原版 AllPlay，启动器里只出现原版 AllPlay（含设置、配对新手机），不再显示单独控制页。AllPlay 1.0.9。
- 2027-01-02 蓝牙行车切换：重编上游 `allplay-rootd`，`rootd_front_park_blocker()` 不再要求 P 挡/零速，修复行车或 `lv` 返回 `<invalid>` 时蓝牙一直 pending（“切换中”）。AllPlay 1.0.6。
- 2027-01-02 行车可用：两个应用的 `webapp.json` 改为 `allowInDrive: true`，`tpkg.json` 改为 `runtime.allow_in_drive: true`；D 挡行车期间 PlaidBox WebApp 不再被系统暂停或取消固定。AllPlay 1.0.6 / SZK 0.2.5。
- 2027-01-02 图标修正：两个应用的 `icon.png` 由 1024×1024 改为车机启动器统一的 160×160（可见内容 82×82 居中，与已装应用一致）；`scripts/build_app.py` 增加图标尺寸校验。AllPlay 1.0.4 / SZK 0.2.4。
- 2027-01-02 AllPlay 1.0.3：重做控制页 UI/UX，改为接近原版 AllPlay 的一键启动与开关式控制；新增“屏蔽 OTA 更新”（va-block）和“共享 SIM 流量”（sim-share）快捷开关，移除确认弹窗，详情/日志折叠。
- 2027-01-01 后续变更：AllPlay 1.0.2 与 SZK 管理器 0.2.3 移除 P 挡/零速硬门控。AllPlay 启动/重启/自动启动不再读取 `lv`；SZK 的 `parking_gate` 保留为纯诊断（`diagnostic_only: true`），`lv` 返回 `<invalid>`、非 P 挡或非零速不再阻止 apply/revert/restore。自动恢复关闭、EAP/A 不自动恢复、不自动应用补丁、卸载不自动回滚等边界不变。
- 2027-01-01 发布验证：AllPlay 1.0.2（2,071,827 B，SHA-256 `af9f917d975d346b9d2440ccbe25dce957714ba5fa3450090aa53c80723fd39a`）与 SZK 管理器 0.2.3（44,742,952 B，SHA-256 `13beeac26d9b5d909f2274aafd76e600c45dee452eb0f396b0371722488a8be7`）已提交（`0acfc00`）并通过 GitHub Pages workflow `53160891338` 发布成功；`verify_source.py source --require-signature` 通过（公钥指纹 `00557ac77dd0191e7ac5322c4db3dd672e2470445e2a2e1de4038c2d3a836b1e`）；线上 `index.json` 已包含 1.0.2 与 0.2.3（同时保留 AllPlay 1.0.1/1.0.0 及 SZK 0.2.2/0.2.1/0.2.0/0.1.0），两个新包 HTTP 下载大小与索引一致、SHA-256 与索引一致；本地测试 34 项通过。车辆侧未安装、未执行任何 apply。

- 完成 `tesla-appstore-index/v2` 构建链：`scripts/build_app.py`、`scripts/build_index.py`、`scripts/build-*.sh`；索引默认基址为 `https://keh4l.github.io/Tesla-PlaidBox-App`，生成 `source/index.json`、`source/index.json.sig` 与两个包。
- AllPlay（`tesla-plaidbox.allplay` v1.0.2 已发布，线上保留 1.0.1/1.0.0）应用包已完成本地实现：Web 控制页、L4 helper、伴生 service、日志、蓝牙/热点请求、卸载清理；内置 `reference/allplay` 的 300.12 部署包并在构建/运行时双重校验。
- AllPlay 首次 L4 安装不会自动启动：控制页显示“等待首次启动”，用户手动点击启动后才写入 `user-started`。1.0.2 起启动/重启/自动启动不再检查 `VAPI_shiftState`/`VAPI_vehicleSpeed`，界面仅保留 Ready + P 挡使用提醒；上游蓝牙切换仍要求 Ready + P 挡。
- SZK 管理器（`tesla-plaidbox.szk-patches` v0.2.3 已发布，线上保留 0.2.2/0.2.1）已接入打包的 SZK 核心引擎和 CPython 3.11.18 运行时，在车机本地 root 执行（`SZ_LOCAL=1`）；`apply`/`revert`/`switch-status` 按功能 ID 调用真实引擎，UI 显示实际状态。运行时不经过 Mac SSH/Tailscale。
- SZK 操作的引擎调用在后台 worker 中执行，helper 立即返回 job 并供 UI 轮询，避免 PlaidBox 12 秒 helper 超时；同一时间只允许一个 SZK 操作。服务启动只做运行时解包预热，不自动恢复补丁。
- SZK 依赖/共享副本保护：EAP 先于 A 区；EAP 变更前需回滚 A 区；`mcu` 与 `webcam_full` 按共享副本顺序检查；`mcu` 包含 `live`；`webcam_full` 回滚会联动 `mcu`/`live`。自动恢复关闭；手动 `restore confirm` 只恢复记录的 B/C 区，EAP/A 区排除。
- SZK 0.2.3 移除 0.2.1 引入的 P 挡/零速硬门控：`apply`、`restore`、`revert` 不再被阻断；status 仍通过 `/usr/local/bin/lv` 读取 `VAPI_shiftState`/`VAPI_vehicleSpeed`，写入 `parking_gate`（`diagnostic_only: true`）仅作诊断。`lv` 缺失、超时、退出码非零、空输出、`<invalid>`、非 P 或非零速均不会阻止操作。
- SZK 0.2.2 卸载竞争保护（自 0.2.1 引入）：`on-uninstall` 与 job 队列共用锁；无活动 job 时清理 DATA_DIR，有活动 job 时保留 DATA_DIR 并写入 `uninstall.json`（`active_job_preserved`），禁止新 job。worker 在开始前及功能之间的安全边界检查该标记，退出时记录 `canceled_by_uninstall` / `worker_exited`；状态/操作结果包含这些字段。PlaidBox 忽略 on-uninstall 退出码时，标记仍阻止 worker 启动新的写入。
- SZK 0.2.2 把管理器、`local_backend.py`、打包引擎模块、`catalog.tsv` 和 `features.json` 复制到 `$DATA_DIR/engine/` 并从该目录执行，worker 不再依赖卸载后会被删除的应用目录；应用目录移除后仍可从 DATA_DIR 加载模块。
- 重装/升级启动清理：`service/run` 的 `__bootstrap` 在运行时与引擎副本就绪后调用 manager `__startup`，并在 queue lock 下检查 `uninstall.json`、`job.json` 和 worker PID。marker 为 `worker_exited` 且无活动 worker 时，删除 marker 与旧 job 状态（记录 `startup.json`）并允许新操作；marker 为 `active_job_preserved`、worker 仍活动或 marker 状态未知时保留 blocker 等 worker 退出。
- SZK status 仍为同步实现；响应新增 `status_duration_ms`、`status_timing`（分模块毫秒、12s 预算、near/over 标志），并写入 `$DATA_DIR/status-timing.json`。尚未在车机实测 12s 桥接超时；实车测量后再决定是否改异步/cache，当前未凭猜测重构。
- 卸载策略保持：卸载管理器不自动回滚已应用补丁，也不修改 `/home/tesla/.trs_state.json`；卸载前必须逐项回滚。没有加入自动回滚，也没有加入 EAP 后置保持。
- AllPlay 1.0.1 包：2,072,626 B，SHA-256 `655fbeae01a192047044cd075b05cd5af3d9b8f65ee898a931c930003d02de2f`（已发布；在线验签及包大小/哈希与索引一致；线上保留 1.0.0）。
- 兼容范围调整：AllPlay 1.0.1 与 SZK 0.2.2 的 `tpkg compatibility` 均为 `fw_min=2026.26.300`、`fw_max=2026.26.300.12`；SZK 仍使用 `build_profile=amd30012` 锁定写入；当前 DATA_DIR 保持 `/opt/games/usr/appstore/var/tesla-plaidbox.szk-patches`，不使用 `/home` 方案。
- SZK 0.2.2 包：44,743,309 B，SHA-256 `78fd8bce74b8ea13134da585351b12e3f6534cbc2f95a410a809e5bb8cdab96d`（已发布；在线验签及包大小/哈希与索引一致；线上保留 0.2.1）。
- `features.json` 已按当前 noelon 行为修正：保留 `hermes-livestream`，`mcu`/`live`/`webcam_full`/`noflash` 不再标记 noelon 冲突；所有高风险项统一标记 `requires_revalidation: true`。
- 在线发布已实际完成：`https://keh4l.github.io/Tesla-PlaidBox-App/index.json`、`index.json.sig`、包和图标均返回 HTTP 200；索引为 ECDSA P-256 签名，线上包 SHA-256 与索引一致。`.github/workflows/pages.yml` 运行测试、校验 URL/文件哈希/签名后部署 `source/`；`source/pkgs/`、`source/icons/`、索引与签名作为发布产物提交。当前仓库为公开仓库。AllPlay 1.0.1 与 SZK 0.2.2 已通过 Pages workflow `53157125630` 发布并在线上验证；索引同时保留 AllPlay 1.0.0 以及 SZK 0.2.1/0.2.0/0.1.0。
- 索引已用仓库外保存的 ECDSA P-256 密钥签名，公钥指纹 `00557ac77dd0191e7ac5322c4db3dd672e2470445e2a2e1de4038c2d3a836b1e`；私钥不入库。签名源按包请求的 L4 安装，未签名调试源才默认 L1 且需要手动选 L4。
- 在线源安装流程、签名说明与 1.0.0 → 1.0.1 在线升级测试方案见 `docs/first-run-and-signing.md`。
- 本地测试 `bash scripts/test-local.sh` 通过（34 项）；覆盖包格式/Pages URL 索引/payload 哈希、ECDSA 签名与校验、AllPlay 生命周期和卸载清理、非 P/非零速/`<invalid>` 不阻断启动与重启、SZK helper/队列/依赖顺序/手动恢复、`lv` 引号解析与挡位/车速仅诊断不阻断、活动 job 卸载/无 job 清理/新 job 阻止/worker 安全边界、重装启动清理与活动/非活动 worker 分支、DATA_DIR 引擎副本在应用目录移除后加载、status 分模块耗时与 telemetry、无 SSH 检查和打包引擎本地执行。
- 2027-01-01 23:00 只读预检实际连接成功一次（`root@100.118.39.82`，rc=0，约 1 秒）；未安装、未应用、未重试。结果是：`infoz`，`product-release=feature-2026.26.300-fsd-cn-v2-10-4edbc2fc76`，PlaidBox 2.9.9（release 目录另有 2.10.0），`webapps` 无 AllPlay/SZK；`/home/tesla/.trs_state.json={}`；未发现 SZK bind-mount；`lv` 当时返回 `<invalid>`，挡位/零速需车辆进入 Ready + P 挡后再确认；`/opt/games/usr` 确认有 164.5G 可用，根分区 100% 不是本轮阻塞；`sources.json`/`installed.json` 使用 `jq` 时因 AppArmor 限制报 Permission denied，用户确认用 `cat` 可读、源 `tesla-plaidbox-app` 已存在且签名有效、已安装应用无 AllPlay/SZK；`/usr/local/bin/lv`、`get-local-dv`、`jq`、`tar`、`sha256sum`、`timeout`、`setsid`、`flock`、`curl` 可用，系统 `python3` 和 `aa-status` 缺失；AppArmor 模块启用，当前 shell profile 为 unconfined。
- 差异处理：只读 `reference/szk/szk-mac/restore.py` 仍保留旧的“EAP 最终保持”步骤；0.2.2 已打包的副本移除了该步骤，EAP 调用改为 `do_autostart=False`，并且管理器不会自动调用 `restore.py`。参考文件保留为历史证据，不被执行。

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
  - 只读参考文件 `reference/szk/szk-mac/restore.py` 实际仍在末尾保留“EAP 最终保持”步骤；这与当初记录的“没有之后写 VAPI_autopilot”不一致。0.2.2 打包副本已移除它，但未在实车验证，且管理器不会自动调用。
- U 盘 agent 的两个已确认 bug：
  1. 继承 200 MiB udev cgroup，解压 Python 时被 OOM 杀死；已加入迁移到 `/sys/fs/cgroup/memory/apps/cgroup.procs`。
  2. 完整镜像原先不写状态文件，安全盘清空状态后不会执行 SZK；已改为在 SZK 恢复前写入所选状态。
- 车机当前状态在仓库创建时**未确认**：若没有插入新镜像/没有重启，可能仍是干净状态或安全盘状态；新会话应先连车机确认 `/home/tesla/.trs_state.json` 和挂载数量。

## 已知未完成

- 自定义源、两个应用包已本地构建；尚未在车机 PlaidBox 中添源、安装、授权 L4 或卸载验证。
- SZK 管理器 0.2.3 的本地运行时、依赖检查、手动恢复策略、诊断字段、卸载竞争保护和打包已完成本地测试；尚未在车机安装或执行任何真实补丁功能，status 耗时也尚未实车测量。
- SZK 自动恢复保持关闭；旧流程和 EAP 后置保持未接入。P 挡/零速硬门控已在 0.2.3 移除，挡位/车速仅作诊断；后续需在只读预检后逐功能实车验证。
- 手机端实时摄像头 App 补丁未做（车机侧能力开关属于 SZK 范畴，当前不默认启用）。
- `noelon` 会禁用 16 个后台服务并封堵 odin 远程执行；未参与最后的选配集合。
