# SZK 管理器（本地骨架）

- app_id：`tesla-plaidbox.szk-patches`
- 版本：`0.1.0`
- 权限：L4
- 当前状态：仅本地 UI、功能清单和 helper 接口，**运行时禁用**

## 已实现

- `http/features.json`：13 个功能 ID、说明、风险、前置条件、冲突和“接入前需重验”标记。
- `http/`：按功能 ID 展示开关（`subswitch-toggle` 接口）、状态查询、应用（`apply`）、回滚（`revert`）。
- `backend/helper.sh` + `backend/szkctl.sh`：支持 PlaidBox 直接参数与 bridge 单字符串 `helper_args`；任何写操作都返回 `code: runtime_disabled`，不写文件、不访问车机。
- `service/run`：仅写心跳；不读 `/home/tesla/.trs_state.json`，不调用任何 SZK 模块。
- `on-uninstall`：只清理本应用自己的 PlaidBox 数据目录；不改动 SZK 状态文件或车机挂载。

## 明确未实现

- 不包含 `reference/szk/` 的脚本、Python 运行时、状态文件和功能实现。
- 不执行补丁应用/回滚、DataValue 写入、服务重启、开机自动恢复或任何后置保持步骤。
- 不提供 PlaidBox 顶栏/快捷子开关 surface；这些接口可在后续运行时设计通过后接入。

## 为什么要停在骨架

- `docs/status.md` 与 `docs/architecture.md` 要求重新验证 SZK 的恢复顺序，尤其是 EAP、A 区和 noelon，并禁止沿用旧的完整自动恢复流程。
- 当前只读参考 `reference/szk/szk-mac/restore.py` 仍包含一个 EAP 后置保持调用，与 `docs/status.md` 描述的已验证顺序存在差异；因此不能直接打包/调用这份恢复脚本。
- 之前的异常包括主驾占用检测失效、驾驶员切换转圈和座椅不调；仅回滚补丁未立即恢复，需要通过重启和重新设计的顺序做专项验证。

## 后续接入运行时的前置条件

1. 明确功能注册表、依赖检查和状态格式；逐项对应 `docs/feature-catalog.md` 中的 ID。
2. 重新设计并评审 restore 顺序，默认禁用自动恢复，禁止未经验证的后置保持步骤。
3. 新建独立的运行时执行层，不在现有恢复脚本上直接加包装。
4. 在测试环境验证状态查询、应用、回滚、卸载回滚、失败路径和重启恢复。
5. 任何车机操作和实车验证均需用户事先明确同意。

## 构建与测试

```sh
bash scripts/build-app.sh szk-patches
bash scripts/test-local.sh
```
