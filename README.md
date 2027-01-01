# Tesla-PlaidBox-App

PlaidBox 自定义软件源与原生功能封装：

- **AllPlay（无线 CarPlay）**：以伴生服务形式安装、启动和卸载。
- **SZK 车机补丁**：用一个管理器应用承载各功能开关；按组应用/回滚、记录状态并处理重启后的恢复。

> 当前在线源：`https://keh4l.github.io/Tesla-PlaidBox-App/index.json`（GitHub Pages，ECDSA P-256 签名索引）。AllPlay 1.0.10 与 SZK 管理器 0.2.6 已发布（兼容范围 `2026.26.300`–`2026.26.300.12`），线上同时保留旧版本（AllPlay 1.0.9/1.0.8/1.0.7/1.0.6/1.0.5/1.0.4/1.0.3/1.0.2/1.0.1/1.0.0、SZK 0.2.5/0.2.4/0.2.3/0.2.2 等）。车机安装、卸载和 SZK 操作尚未执行，需先完成只读预检并逐项确认。
>
> **新会话请先读**：[`docs/status.md`](docs/status.md)（车辆/验证状态与交接）、[`reference/incident-2027-01-01.md`](reference/incident-2027-01-01.md)（SZK 故障记录）、[`docs/feature-catalog.md`](docs/feature-catalog.md)（功能 ID 与依赖）、[`reference/README.md`](reference/README.md)（参考资料索引）。

## 目标平台

- Tesla INFOZ **2026.26.300–2026.26.300.12 / AMD** 兼容范围。
- PlaidBox 2.9.x，自定义源协议 `tesla-appstore-index/v2`。
- 其他平台/构建需单独验证，不默认启用。

## 应用包

| 源码目录 | PlaidBox app_id | 状态 | 说明 |
|---|---|---|---|
| `apps/allplay` | `tesla-plaidbox.allplay` | 本地实现完成，待实车/商店验证 | L4 WebApp + 伴生服务；首次安装等待用户点击启动，启动/重启不再受 P 挡/零速阻断，支持停止、日志、蓝牙/热点请求与卸载清理 |
| `apps/szk-patches` | `tesla-plaidbox.szk-patches` | 本地安全加固完成，待实车验证 | 打包 SZK 核心引擎与 CPython 运行时，车机本地 root 按功能 ID 查询/应用/回滚；挡位/车速仅作诊断；自动重启恢复关闭，手动恢复仅 B/C 区；卸载不自动回滚补丁 |

构建：

```sh
bash scripts/build-all.sh
bash scripts/test-local.sh
```

产物在 `dist/` 与 `source/pkgs/`，源索引为 `source/index.json`，默认使用 GitHub Pages 基址 `https://keh4l.github.io/Tesla-PlaidBox-App`。`source/pkgs/`、`source/icons/`、`index.json` 和 `index.json.sig` 作为发布产物提交；GitHub Actions 校验测试、文件哈希和签名后部署到 Pages。

在线源安装、签名流程和 1.0.0 → 1.0.1 升级测试方案见 [docs/first-run-and-signing.md](docs/first-run-and-signing.md)。1.0.1/0.2.2 已发布。未签名源才会被商店默认降为 L1；当前签名源按包请求的 L4 安装。仓库已公开。

SZK 功能范围包括（实车逐项验证后再按需启用）：`vent`、`otahide`、`fsd`、`drivemodes30012`、`theater30012`、`summon30012`、`sr`、`eap`、`mcu`、`webcam_full`、`noflash`、`noelon` 等。

## 仓库结构

```
apps/
  allplay/          AllPlay 商店应用包
  szk-patches/      SZK 管理器商店应用包
source/             在线源的 index.json、签名、包与图标（Pages 发布目录）
scripts/            构建、签名、验证与测试脚本
.github/            GitHub Actions 的 Pages 发布流程
docs/               架构、包格式和测试说明
```

## 关键约束

- PlaidBox 普通应用是 Chromium WebApp；AllPlay 和 SZK 的 native/root 操作需要 **L4 伴生服务 + backend/helper.sh**。
- 软件源包格式：顶层目录名为 `<app_id>`，包含 `tpkg.json`、`webapp.json`、`config`、可选 `backend/helper.sh`、`service/run`/`service/stop` 和资源。
- 源码中不放任何 SSH 私钥、车机私钥、令牌或带凭据的 URL。
- SZK 补丁属于运行时 bind-mount，重启即失效；管理器保存启用集合，0.2.6 自动恢复关闭，手动确认仅恢复 B/C 区。挡位/车速仅作诊断，不再阻止 apply/restore/revert；卸载管理器不自动回滚，卸载前需逐项回滚。
