# 2027-01-01 今晚成果备份

> **⚠️ 2027-01-01 03:30 更新（重要）**
> 完整的 SZK 自动恢复镜像在实车上出现了副作用：切换驾驶员一直转圈、座椅不调整；随后倒车影像也不显示。逐个回滚 `noelon`、EAP 和部分补丁后问题没有立即消失，但**长按方向盘左右滚轮重启车机后全部恢复正常**。
> 目前判断是运行时补丁/状态导致，不是硬件故障。**在没有逐组验证前，`images/experimental/tesla-full-usb-30012-amd.img.gz`（完整 SZK 自动恢复）请勿用于日常恢复。**
> 逐组应用时这些功能都曾正常；但用本地重放（U 盘同款路径）并额外做 EAP 最终复写后，驾驶员占用检测再次失效，重启恢复——疑似恢复顺序/时序问题，尚未最终定位。
> 现在改用安全镜像 **`images/plaidbox-allplay-clean-30012-amd.img.gz`**：只装 PlaidBox + AllPlay（含热点/蓝牙请求），不应用任何 SZK 补丁，并把 `/home/tesla/.trs_state.json` 重置为 `{}`。SZK 的 ⑥ 功能待逐组验证后再重新制作镜像。
> 车机现在已重启为干净状态，尚未插 U 盘；PlaidBox、AllPlay、Tailscale 暂时不在。把 U 盘插到 Mac 上刷入安全镜像即可恢复它们。

## 今晚做了什么（摘要）

适用车机：**Tesla 2026.26.300.12 / AMD（hostname `infoz`）**，Build ID 与 allplay-tesla 的 `2026.26.300.12` profile 完全一致。

1. **PlaidBox 2.9.9**：通过 Bruce-Ming 的 LVM U 盘漏洞链安装（`/opt/games/usr/appstore`，内存 bind-mount）。
2. **AllPlay（无线 CarPlay）**：从 `XiaoMiku01/allplay-tesla`（commit `37a2c252…`）源码编译，按 `ALLPLAY_QTCAR_PROFILE=2026.26.300.12` 构建，部署在 `/tmp/allplay-tesla`。
3. **SZK tesla-rootssh 的 ⑥ 车机补丁**（当前全部处于“待逐组验证”状态，车机上已因重启清空）：
   - A 区远程摄像头/哨兵、能力全放开、实时哨兵、不闪灯
   - B 区 `vent`、`fsd`(24)、`otahide`(4)、`drivemodes30012`(26)、`theater30012`(4)、`summon30012`(2)、`noelon`(16 服务 + odin)
   - C 区 SR 增强 + 路口鸟瞰（side=2）
   - D 区 AMD 300.12 EAP（含 `qtcar-startup` 加载补丁与 VAPI 保持）
4. **两版 U 盘镜像**：
   - **安全版**：PlaidBox + AllPlay；SZK 层不执行，并把车机状态文件清空。
   - **实验版（暂勿用）**：在安全版基础上追加自包含 SZK 自动重放（Python 3.11 + SZK 脚本 + 状态文件）。

## 如果 U 盘丢了

**用安全版镜像刷一支新 U 盘**（≥256 MB，整盘覆盖）：

```sh
cd flash
shasum -a 256 -c ../images/SHA256SUMS.txt --ignore-missing
sudo /usr/bin/python3 usb_lvm_tool.py flash --disk /dev/diskN \
  --image "$(cd ../images && pwd)/plaidbox-allplay-clean-30012-amd.img.gz"
```

- 先 `diskutil list external` 确认 `/dev/diskN` 是那支专用 U 盘。
- macOS 26 的 TCC 可能拒绝 root 直接写 `/dev/rdiskN`；给终端「完全磁盘访问权限」，或插上 U 盘后让我代刷。
- 安全镜像未压缩 136,650,752 B，SHA-256 `abc7964ec1becabaefb180bddb2510847aaa60f3f91af5df0fe7d6b1eab6108a`；压缩包 SHA-256 `8f020fb772cde13d328f238aedcf4381c2d8b75a40d418f5d8f133aad2419374`。
- 实验版镜像保留在 `images/experimental/`，仅供研究，不要用于日常恢复。

## 插安全 U 盘后的行为

1. 车机插盘（重启后）：
   - 安装/重激活 PlaidBox；
   - 安装并启动 AllPlay（热点、蓝牙请求）；
   - 写入 `/home/tesla/.trs_state.json` = `{}`；
   - 不应用任何 SZK 补丁；
   - 回执：`PLAIDBOX_USB_RESULT rc=0`、`ALLPLAY_USB_RESULT rc=0`、`SZK_USB_RESULT disabled`。
2. 重启后 PlaidBox、AllPlay、Tailscale 会恢复，车机原有核心功能（驾驶员配置、倒车影像等）不再被这些 SZK 补丁影响。
3. 如果确认需要继续启用 SZK 功能，需要按组重新验证；脚本和状态备份都在本目录。

## 远程登录（需要先插安全 U 盘恢复 Tailscale）

Tailscale 里车机是 `100.118.39.82`（`tesla-car`），使用 **Tailscale SSH**：

```sh
ssh root@100.118.39.82
```

tailnet 的 `ssh` 规则已允许 `keh4l@` 以 root 登录；如果规则被改，需要在 Tailscale Access Controls → Tailscale SSH 重新添加。普通 sshd 的 2222 端口需要单独的私钥/密码，本轮未能用它登录。

SZK 手动恢复命令（车机在线时；状态文件目前被安全镜像清空，未来验证前需要自行写入所需状态）：

```sh
cd szk/szk-mac
python3 restore.py --status
python3 restore.py --restore
```

## 目录内容

| 路径 | 说明 |
|---|---|
| `images/plaidbox-allplay-clean-30012-amd.img.gz` | **当前推荐的安全 U 盘镜像**（仅 PlaidBox + AllPlay） |
| `images/experimental/tesla-full-usb-30012-amd.img.gz` | 实验性完整 SZK 自动恢复镜像（**暂勿用**） |
| `images/SHA256SUMS.txt` | 两版镜像的 SHA-256 |
| `images/plaidbox-allplay-clean-manifest.json`、`images/experimental/full-SZK-manifest.json` | 两版镜像的构建信息 |
| `flash/usb_lvm_tool.py`、`flash/flash-macos.sh` | 刷盘/检查工具；默认刷安全版 |
| `build/clean-usb-builder.tar.gz` | 安全版镜像的完整重建目录 |
| `build/usb-builder.tar.gz` | 实验版完整 SZK 镜像的重建目录 |
| `build/allplay-tesla-deploy.tar.gz` | AllPlay 已编译部署包 |
| `build/szk-mac.tar.gz` | SZK 脚本包（含本地回放适配） |
| `build/sources/` | AllPlay 源码、SZK 源码、FFmpeg 6.1.5、Qt 4.8.7 头文件 .deb |
| `build/patches/allplay-build-ffmpeg-lrintf.patch` | 为 glibc 2.39 修 FFmpeg 编译的补丁 |
| `szk/szk-mac/` | 已适配本车/Tailscale 的 SZK 脚本（含 EAP 修复、本地模式等） |
| `szk/trs_state.json` | 车机之前的完整 SZK 状态备份（当前车机上状态已被清空） |
| `szk/auto_restore_watch.sh` | 过渡用的 Mac 自动重放脚本（LaunchAgent 已停用） |
| `notes/build-and-state.md` | 构建、状态、事故记录等详细笔记 |
| `notes/szk-local-adaptations.diff` | SZK 脚本相对上游的本地改动 |

## 已知未完成 / 注意

- **SZK ⑥ 功能待重新验证**：完整镜像使用后出现驾驶员切换转圈/座椅不动、倒车影像不显示，重启后恢复；需要逐组重新应用并测试，找到触发补丁后再更新安全镜像。当前不要用实验性完整镜像。
- **手机端实时摄像头 App 补丁未做**：iPhone 不能走 Android LSPosed；需要改 iOS Tesla App（Hermes bundle）或 Android root+LSPosed 方案。车机侧能力相关补丁当前也处于未应用状态。
- AllPlay 蓝牙需车机 Ready + P 挡才会接管；热点自动打开。
- `noelon` 会停用 16 个后台服务并封堵 odin 远程执行，本次已回滚；是否重新启用待验证。
- 所有 SZK 补丁都是内存/bind-mount 或运行时状态，车机重启即失效。
- 本目录仅用于自己拥有或获授权的车辆；涉及 FSD/EAP/摄像头等修改，务必驻车操作并自行评估风险。
