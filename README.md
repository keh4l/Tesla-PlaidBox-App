# Tesla-PlaidBox-App

PlaidBox 自定义软件源与原生功能封装：

- **AllPlay（无线 CarPlay）**：以伴生服务形式安装、启动和卸载。
- **SZK 车机补丁**：用一个管理器应用承载各功能开关；按组应用/回滚、记录状态并处理重启后的恢复。

> 项目刚创建，当前为仓库骨架，安装包和应用实现将按 `docs/architecture.md` 逐步补齐。
>
> **新会话请先读**：[`docs/status.md`](docs/status.md)（车辆/验证状态与交接）、[`reference/incident-2027-01-01.md`](reference/incident-2027-01-01.md)（SZK 故障记录）、[`docs/feature-catalog.md`](docs/feature-catalog.md)（功能 ID 与依赖）、[`reference/README.md`](reference/README.md)（参考资料索引）。

## 目标平台

- Tesla INFOZ **2026.26.300.12 / AMD** 优先。
- PlaidBox 2.9.x，自定义源协议 `tesla-appstore-index/v2`。
- 其他平台/构建需单独验证，不默认启用。

## 计划中的应用

| App | 类型 | 说明 |
|---|---|---|
| `allplay` | L4 WebApp + 伴生服务 | 安装后解包并启动 AllPlay；卸载时停止服务并清理运行文件 |
| `szk-patches` | L4 WebApp + backend helper | SZK 功能管理器，功能作为子开关启用/关闭；卸载时回滚已启用功能 |

SZK 功能范围包括（按实际测试结果启用）：`vent`、`otahide`、`fsd`、`drivemodes30012`、`theater30012`、`summon30012`、`sr`、`eap`、`mcu`、`webcam_full`、`noflash`、`noelon` 等。

## 仓库结构

```
apps/
  allplay/          AllPlay 商店应用包
  szk-patches/      SZK 管理器商店应用包
source/             自定义软件源的 index.json 与打包产物
scripts/            构建、签名、发布与测试脚本
docs/               架构、包格式和测试说明
```

## 关键约束

- PlaidBox 普通应用是 Chromium WebApp；AllPlay 和 SZK 的 native/root 操作需要 **L4 伴生服务 + backend/helper.sh**。
- 软件源包格式：顶层目录名为 `<app_id>`，包含 `webapp.json`、`config`、可选 `backend/helper.sh`、`service/start`/`service/run` 和资源。
- 源码中不放任何 SSH 私钥、车机私钥、令牌或带凭据的 URL。
- SZK 补丁属于运行时 bind-mount，重启即失效；管理器需要保存用户启用的功能集合，并负责启动后的重放。
