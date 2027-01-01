#!/usr/bin/env python3
"""SZK manager orchestration for tesla-plaidbox.szk-patches 0.2.1.

The manager validates the feature catalog, turns raw module status into
per-feature status, enforces dependency/order rules, and calls the packaged
head-unit backend. It never performs ssh/tailscale access.
"""
from __future__ import annotations

import copy
import datetime
import fcntl
import json
import os
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

APP_ID = "tesla-plaidbox.szk-patches"
DEFAULT_CATALOG = Path(__file__).resolve().parent.parent / "http" / "features.json"
A_ZONE = ("mcu", "live", "webcam_full", "noflash")
ACTIVE_STATES = {"on", "partial", "staged"}
KNOWN_STATES = {"on", "off", "partial", "staged", "unknown"}
A_ZONE_EXCLUDED_FROM_MANUAL_RESTORE = {"eap", *A_ZONE}
UNINSTALL_MARKER = "uninstall.json"
STATUS_BRIDGE_BUDGET_MS = 12000
STATUS_BRIDGE_WARN_MS = 10000


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class ManagerError(Exception):
    pass


def load_catalog(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ManagerError("SZK 功能清单缺失或格式无效: %s" % exc) from exc
    if not isinstance(data, dict) or not isinstance(data.get("features"), list):
        raise ManagerError("SZK 功能清单缺失 features 数组")
    return data


def parse_binding(feature):
    binding = feature.get("runtime_binding")
    if not isinstance(binding, str) or not binding:
        return None, None, "missing_runtime_binding"
    if binding in {"sr", "eap", "mcu", "webcam_full", "noflash", "live"}:
        return binding, None, None
    kind, sep, target = binding.partition(":")
    if not sep or not target:
        return None, None, "invalid_runtime_binding"
    if kind == "car_patch_group":
        return "car_patch_group", target, None
    if kind == "car_patch_noelon":
        return "car_patch_noelon", target, None
    return None, None, "unsupported_runtime_binding"


def _active(state):
    return state in ACTIVE_STATES


def _unsafe(state):
    return state in ACTIVE_STATES or state == "unknown"


class Manager:
    def __init__(self, catalog_path, backend, backend_error=None):
        self.catalog_path = Path(catalog_path)
        self.catalog = load_catalog(catalog_path)
        self.backend = backend
        self.backend_error = backend_error
        self.features = self.catalog.get("features", [])
        self.by_id = {}
        for item in self.features:
            fid = item.get("id") if isinstance(item, dict) else None
            if not isinstance(fid, str) or not fid or fid in self.by_id:
                raise ManagerError("SZK 功能清单包含无效或重复的功能 ID")
            self.by_id[fid] = item

    # ------------------------------------------------------------ status mapping
    def _snapshot(self):
        if self.backend is None:
            raise ManagerError(self.backend_error or "本地运行时不可用")
        groups = []
        for feature in self.features:
            kind, target, err = parse_binding(feature)
            if err:
                continue
            if kind in ("car_patch_group", "car_patch_noelon") and target:
                groups.append(target)
        return self.backend.snapshot(groups)

    def _group_status(self, snapshot, group_id):
        cp = snapshot.get("car_patch") or {}
        if cp.get("ok") is not True:
            return "unknown", "car_patch 状态查询失败", {}
        group = ((cp.get("groups") or {}).get(group_id))
        if not isinstance(group, dict):
            return "unknown", "功能组状态缺失", {}
        state = group.get("state", "unknown")
        if state not in KNOWN_STATES:
            state = "unknown"
        detail = {
            "patches": group.get("patches"),
            "total_patches": group.get("total_patches"),
            "mounted": group.get("mounted"),
            "svc_stubbed": group.get("svc_stubbed"),
            "svc_total": group.get("svc_total"),
            "odin_patched": group.get("odin_patched"),
            "skipped": group.get("skipped"),
        }
        return state, None, detail

    def _eap_status(self, snapshot):
        eap = snapshot.get("eap") or {}
        if eap.get("ok") is not True:
            return "unknown", "EAP 状态查询失败", {}
        flags = eap.get("flags") or {}
        guard = snapshot.get("eap_guard")
        core = bool(flags.get("eap_enhanced")) and bool(flags.get("eap_summon")) and bool(flags.get("eap_autopark"))
        if guard is True and core and flags.get("eap_running") and not flags.get("eap_disabled"):
            state = "on"
            detail = "EAP Utils 保护、VAPI 状态与 keepalive 已生效"
        elif guard is True or flags.get("eap_running") or flags.get("eap_enhanced") or flags.get("eap_summon") or flags.get("eap_autopark"):
            state = "partial"
            detail = "EAP 处于部分生效状态"
        else:
            state = "off"
            detail = "未检测到生效的 EAP 保护"
        warnings = []
        if flags.get("eap_hook"):
            warnings.append("发现旧 fixip.sh EAP 自启动钩子；重新应用 EAP 会移除它，避免绕过管理器")
        if flags.get("eap_vapi_gaveup"):
            warnings.append("keepalive 报告 VAPI 写入后回落并已停手")
        return state, None, {"detail": detail, "flags": flags, "warnings": warnings}

    def _mcu_status(self, snapshot):
        mcu = snapshot.get("mcu") or {}
        if mcu.get("ok") is not True:
            return "unknown", "A 区状态查询失败", {}
        flags = mcu.get("flags") or {}
        core = [
            bool(flags.get("bind_mounted")),
            bool(flags.get("flag_file")),
            bool(flags.get("gui_guarded")),
            bool(flags.get("live_ready")),
        ]
        if all(core):
            state = "on"
        elif any(core):
            state = "partial"
        else:
            state = "off"
        return state, None, {"flags": flags, "raw": mcu.get("raw") or {}}

    def _webcam_full_status(self, snapshot):
        mcu = snapshot.get("mcu") or {}
        if mcu.get("ok") is not True:
            return "unknown", "A 区状态查询失败", {}
        flags = mcu.get("flags") or {}
        raw = mcu.get("raw") or {}
        vapim = str(raw.get("vapim", "")).lower() in ("yes", "1", "true")
        if flags.get("webcam_full_ready") is True:
            state = "on"
        elif vapim:
            state = "partial"
        else:
            state = "off"
        return state, None, {"flags": flags, "vapim": vapim}

    def _noflash_status(self, snapshot):
        mcu = snapshot.get("mcu") or {}
        if mcu.get("ok") is not True:
            return "unknown", "A 区状态查询失败", {}
        return ("on" if (mcu.get("flags") or {}).get("noflash_ready") else "off"), None, {}

    def _live_status(self, snapshot):
        mcu = snapshot.get("mcu") or {}
        if mcu.get("ok") is not True:
            return "unknown", "实时哨兵状态查询失败", {}
        flags = mcu.get("flags") or {}
        gated = bool(flags.get("live_gated_off"))
        cam = bool(flags.get("live_cam_dv"))
        if gated and cam:
            state = "on"
        elif gated:
            state = "partial"
        else:
            # A leftover CAM_DV without the mounted gate is not an active
            # runtime patch after reboot, so do not block mcu recovery on it.
            state = "off"
        return state, None, {"flags": flags}

    def _sr_status(self, snapshot):
        sr = snapshot.get("sr") or {}
        if sr.get("ok") is not True:
            return "unknown", "SR 状态查询失败", {}
        flags = sr.get("flags") or {}
        if not flags.get("build_supported"):
            return "unknown", "当前构建未被 SR 引擎识别，未执行写入", {"flags": flags}
        active = [
            bool(flags.get("md_lib")),
            bool(flags.get("md_zip")),
            bool(flags.get("lib_patched")),
            bool(flags.get("zip_patched")),
        ]
        if all(active):
            state = "on"
        elif any(active):
            state = "partial"
        else:
            state = "off"
        return state, None, {"flags": flags, "raw": sr.get("raw") or {}}

    def _recorded(self, snapshot, feature, kind, target):
        recorded = snapshot.get("recorded") or {}
        if not isinstance(recorded, dict):
            return False
        fid = feature.get("id")
        if kind in ("car_patch_group", "car_patch_noelon"):
            groups = recorded.get("groups") or []
            return isinstance(groups, list) and target in groups
        if kind == "sr":
            return bool(recorded.get("sr"))
        if kind in ("eap", "mcu", "webcam_full", "noflash", "live"):
            return bool(recorded.get(kind))
        return False

    def _feature_observation(self, feature, snapshot):
        kind, target, binding_error = parse_binding(feature)
        if binding_error:
            return {
                "state": "unknown",
                "error": binding_error,
                "detail": {},
                "warnings": [],
                "recorded": False,
            }
        recorded = self._recorded(snapshot, feature, kind, target)
        try:
            if kind in ("car_patch_group", "car_patch_noelon"):
                state, error, detail = self._group_status(snapshot, target)
            elif kind == "sr":
                state, error, detail = self._sr_status(snapshot)
            elif kind == "eap":
                state, error, detail = self._eap_status(snapshot)
            elif kind == "mcu":
                state, error, detail = self._mcu_status(snapshot)
            elif kind == "webcam_full":
                state, error, detail = self._webcam_full_status(snapshot)
            elif kind == "noflash":
                state, error, detail = self._noflash_status(snapshot)
            elif kind == "live":
                state, error, detail = self._live_status(snapshot)
            else:
                state, error, detail = "unknown", "未实现的运行时类型", {}
        except Exception as exc:  # noqa: BLE001
            state, error, detail = "unknown", str(exc), {}
        return {
            "state": state if state in KNOWN_STATES else "unknown",
            "error": error,
            "detail": detail or {},
            "warnings": detail.get("warnings", []) if isinstance(detail, dict) else [],
            "recorded": recorded,
        }

    # ------------------------------------------------------------ policy
    def _build_result(self, snapshot):
        observations = {}
        for feature in self.features:
            observations[feature["id"]] = self._feature_observation(feature, snapshot)
        build_supported = snapshot.get("build_supported") is True
        guard = snapshot.get("eap_guard") is True
        state_by_id = {fid: obs["state"] for fid, obs in observations.items()}
        active_by_id = {fid: _active(state) for fid, state in state_by_id.items()}
        a_zone_unsafe = any(_unsafe(state_by_id.get(fid, "unknown")) for fid in A_ZONE)
        a_zone_active = any(active_by_id.get(fid, False) for fid in A_ZONE)
        raw_gate = snapshot.get("parking_gate")
        if isinstance(raw_gate, dict):
            parking_gate = raw_gate
        else:
            parking_gate = {
                "ok": False, "code": "park_required",
                "reason_code": "parking_gate_missing",
                "reason": "挡位门控状态缺失", "shift": None, "speed": None,
            }
        gate_ok = parking_gate.get("ok") is True
        uninstall_marker = _read_uninstall_marker()
        uninstall_pending = uninstall_marker is not None

        features_out = []
        for feature in self.features:
            fid = feature["id"]
            kind, target, binding_error = parse_binding(feature)
            obs = observations[fid]
            state = obs["state"]
            runtime_supported = binding_error is None
            can_apply = False
            can_revert = False
            apply_code = ""
            apply_reason = ""
            revert_code = ""
            revert_reason = ""
            revert_effects = []
            managed_by = None

            def block_apply(code, reason):
                nonlocal can_apply, apply_code, apply_reason
                can_apply = False
                if not apply_code:
                    apply_code = code
                    apply_reason = reason

            def block_revert(code, reason):
                nonlocal can_revert, revert_code, revert_reason
                can_revert = False
                if not revert_code:
                    revert_code = code
                    revert_reason = reason

            if not runtime_supported:
                block_apply("binding_unavailable", "该功能没有可用的运行时绑定")
                block_revert("binding_unavailable", "该功能没有可用的运行时绑定")
            elif not build_supported:
                block_apply("build_unsupported", "当前构建不是受支持的 2026.26.300.12 AMD，拒绝写入")
                block_revert("build_unsupported", "当前构建不是受支持的 2026.26.300.12 AMD，拒绝回滚")
            elif state == "unknown":
                block_apply("state_unknown", obs.get("error") or "状态未知，先修复/查询车机状态")
                block_revert("state_unknown", obs.get("error") or "状态未知，先修复/查询车机状态")
            else:
                can_apply = state != "on"
                can_revert = _active(state)

            if uninstall_pending:
                if can_apply:
                    block_apply("uninstall_pending", "检测到持久卸载标记：worker 应在安全边界退出，禁止新操作")
                if can_revert:
                    block_revert("uninstall_pending", "检测到持久卸载标记：worker 应在安全边界退出，禁止新操作")
            elif not gate_ok:
                if can_apply:
                    block_apply("park_required", parking_gate.get("reason") or "需 P 挡且车速为 0")
                if can_revert:
                    block_revert("park_required", parking_gate.get("reason") or "需 P 挡且车速为 0")

            if fid == "live" and active_by_id.get("mcu", False):
                managed_by = "mcu"
                if can_apply:
                    block_apply("included_in_mcu", "mcu 已启用并包含实时哨兵；请在 mcu 行处理")
                if can_revert:
                    block_revert("included_in_mcu", "live 由 mcu 包含；先回滚 mcu")

            if fid in A_ZONE and not guard:
                block_apply("eap_guard_required", "需先启用 EAP，并确认 Utils 重启保护哈希匹配")

            if fid == "eap":
                if a_zone_unsafe:
                    block_apply("a_zone_present", "先处理 A 区/实时画面功能（mcu/live/webcam_full/noflash）")
                    block_revert("a_zone_present", "先回滚 A 区/实时画面功能，再变更 EAP")

            if fid == "mcu":
                wf_state = state_by_id.get("webcam_full", "unknown")
                live_state = state_by_id.get("live", "unknown")
                if wf_state != "off":
                    block_apply("webcam_full_present", "webcam_full 当前已启用或状态未知；先回滚它，避免共享副本被重写")
                if state == "off" and live_state in ACTIVE_STATES:
                    block_apply("live_standalone_present", "独立实时哨兵正在运行；先回滚 live")
                if state_by_id.get("webcam_full", "off") != "off":
                    block_revert("webcam_full_present", "先回滚 webcam_full")
                if state_by_id.get("noflash", "off") != "off":
                    block_revert("noflash_present", "先回滚 noflash，mcu 回滚会删除共享 QtCarServer 副本")

            if fid == "live":
                mcu_state = state_by_id.get("mcu", "unknown")
                if mcu_state != "off":
                    if can_apply:
                        block_apply("mcu_present", "mcu 已启用或状态未知；实时哨兵由 mcu 统一管理")
                    if can_revert:
                        block_revert("mcu_present", "mcu 已启用或状态未知；先回滚 mcu")

            if fid == "webcam_full":
                if state_by_id.get("noflash", "off") != "off":
                    block_revert("noflash_present", "先回滚 noflash，webcam_full 回滚会清理共享副本")
                if can_revert:
                    if active_by_id.get("mcu", False):
                        revert_effects.append("mcu")
                    if active_by_id.get("live", False):
                        revert_effects.append("live")

            # Recorded-but-not-present is reported separately; it does not become
            # an automatic apply request. Manual restore is gated by safe metadata.
            recorded = bool(obs.get("recorded"))
            state_effective = state
            state_detail = obs.get("detail") or {}
            status_item = {
                "id": fid,
                "runtime_supported": runtime_supported,
                "runtime_state": state_effective,
                "enabled": state_effective == "on",
                "recorded_enabled": recorded,
                "pending_restore": recorded and state_effective != "on",
                "can_apply": can_apply,
                "can_revert": can_revert,
                "apply_block_code": apply_code,
                "apply_block_reason": apply_reason,
                "revert_block_code": revert_code,
                "revert_block_reason": revert_reason,
                "revert_effects": revert_effects,
                "managed_by": managed_by,
                "state_detail": state_detail,
                "state_error": obs.get("error") or "",
                "warnings": obs.get("warnings") or [],
            }
            features_out.append(status_item)

        warnings = []
        if build_supported is False:
            warnings.append("当前构建未识别为 2026.26.300.12 AMD，写入与回滚已锁定")
        if snapshot.get("eap_guard") is not True:
            warnings.append("EAP Utils 保护未确认；A 区功能的应用被锁定")
        if not gate_ok:
            warnings.append("硬性挡位门控未通过：%s" % (parking_gate.get("reason") or "需 P 挡且车速为 0"))
        if uninstall_pending:
            warnings.append("检测到卸载标记，新的 SZK 操作已停用；等待当前 worker 在安全边界退出")
        for obs in observations.values():
            warnings.extend(obs.get("warnings") or [])
        if not snapshot.get("runtime_available", False):
            warnings.append("SZK 本地运行时不可用")

        recorded_ids = [item["id"] for item in features_out if item["recorded_enabled"]]
        pending_ids = [item["id"] for item in features_out if item["pending_restore"]]
        safe_pending = [
            fid for fid in self._restore_order()
            if fid in pending_ids
            and self.by_id[fid].get("manual_restore_safe") is True
            and fid not in A_ZONE_EXCLUDED_FROM_MANUAL_RESTORE
        ]
        result = {
            "ok": True,
            "app_id": APP_ID,
            "runtime_enabled": bool(snapshot.get("runtime_available", False)),
            "runtime_mode": "local",
            "runtime_reason": "车机本地 root 执行；自动重启恢复关闭",
            "auto_restore_enabled": False,
            "post_apply_hold_enabled": False,
            "state_source": "vehicle_query" if snapshot.get("vehicle_state_observed") else "unavailable",
            "vehicle_state_observed": bool(snapshot.get("vehicle_state_observed", False)),
            "updated_at": now_iso(),
            "build_profile": snapshot.get("build_profile", "unknown"),
            "build_supported": build_supported,
            "eap_guard_present": snapshot.get("eap_guard") is True,
            "parking_gate": parking_gate,
            "uninstall_pending": uninstall_pending,
            "uninstall_state": (uninstall_marker or {}).get("state") if isinstance(uninstall_marker, dict) else None,
            "feature_count": len(features_out),
            "features": features_out,
            "recorded_features": recorded_ids,
            "pending_restore": pending_ids,
            "recovery": {
                "auto_restore_enabled": False,
                "mode": "manual_confirmed",
                "manual_restore_requires_confirmation": True,
                "manual_restore_order": self._restore_order(),
                "manual_restore_candidates": safe_pending,
                "excluded_from_manual_restore": sorted(
                    fid for fid in recorded_ids if fid in A_ZONE_EXCLUDED_FROM_MANUAL_RESTORE
                ),
                "reason": "EAP/A 区未经实车验证，不自动或批量恢复；重启后需逐项确认应用",
            },
            "warnings": list(dict.fromkeys(warnings)),
            "errors": snapshot.get("errors") or [],
        }
        return result

    def _restore_order(self):
        order = self.catalog.get("manual_restore_order")
        if not isinstance(order, list):
            order = [
                "vent", "otahide", "fsd", "drivemodes30012", "theater30012",
                "summon30012", "sr", "noelon",
            ]
        return [fid for fid in order if fid in self.by_id]

    def _feature(self, feature_id):
        if feature_id not in self.by_id:
            raise ManagerError("功能清单中没有这个 ID: %s" % feature_id)
        return self.by_id[feature_id]

    def busy_placeholder(self, job):
        """Fast minimal status while a background operation is running."""
        features = []
        for feature in self.features:
            features.append({
                "id": feature["id"],
                "runtime_supported": True,
                "runtime_state": "unknown",
                "enabled": False,
                "recorded_enabled": False,
                "pending_restore": False,
                "can_apply": False,
                "can_revert": False,
                "apply_block_code": "operation_running",
                "apply_block_reason": "后台操作进行中，完成后刷新真实状态",
                "revert_block_code": "operation_running",
                "revert_block_reason": "后台操作进行中，完成后刷新真实状态",
                "revert_effects": [],
                "managed_by": None,
                "state_detail": {},
                "state_error": "",
                "warnings": [],
            })
        return {
            "ok": True,
            "app_id": APP_ID,
            "runtime_enabled": True,
            "runtime_mode": "local",
            "runtime_reason": "后台 SZK 操作进行中",
            "auto_restore_enabled": False,
            "post_apply_hold_enabled": False,
            "state_source": "cache_pending",
            "vehicle_state_observed": False,
            "updated_at": now_iso(),
            "build_profile": "unknown",
            "build_supported": False,
            "eap_guard_present": False,
            "parking_gate": {
                "ok": False, "code": "operation_running",
                "reason_code": "operation_running",
                "reason": "后台操作进行中，完成后刷新真实状态",
                "shift": None, "speed": None,
            },
            "uninstall_pending": _uninstall_marker_exists(),
            "uninstall_state": (_read_uninstall_marker() or {}).get("state") if _uninstall_marker_exists() else None,
            "feature_count": len(features),
            "features": features,
            "recorded_features": [],
            "pending_restore": [],
            "recovery": {
                "auto_restore_enabled": False,
                "mode": "manual_confirmed",
                "manual_restore_requires_confirmation": True,
                "manual_restore_order": self._restore_order(),
                "manual_restore_candidates": [],
                "excluded_from_manual_restore": [],
                "reason": "后台操作进行中，暂不提供恢复候选",
            },
            "warnings": ["SZK 后台操作进行中，状态将在完成后自动刷新"],
            "errors": [],
        }

    def _parking_gate_now(self):
        if self.backend is None:
            return {
                "ok": False, "code": "park_required",
                "reason_code": "backend_unavailable",
                "reason": self.backend_error or "本地运行时不可用",
                "shift": None, "speed": None,
            }
        gate_method = getattr(self.backend, "parking_gate", None)
        if callable(gate_method):
            try:
                gate = gate_method()
                if isinstance(gate, dict):
                    return gate
            except Exception as exc:  # noqa: BLE001
                return {
                    "ok": False, "code": "park_required",
                    "reason_code": "gate_exception",
                    "reason": "挡位门控检查异常: %s" % exc,
                    "shift": None, "speed": None,
                }
        try:
            gate = self.status().get("parking_gate")
            if isinstance(gate, dict):
                return gate
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False, "code": "park_required",
                "reason_code": "gate_exception",
                "reason": "挡位门控检查异常: %s" % exc,
                "shift": None, "speed": None,
            }
        return {
            "ok": False, "code": "park_required",
            "reason_code": "parking_gate_missing",
            "reason": "挡位门控状态缺失", "shift": None, "speed": None,
        }

    def _uninstall_requested(self):
        return _uninstall_marker_exists()

    def status(self):
        started_at = time.monotonic()
        snapshot = self._snapshot()
        snapshot_finished = time.monotonic()
        result = self._build_result(snapshot)
        total_ms = round((time.monotonic() - started_at) * 1000, 1)
        build_ms = round((time.monotonic() - snapshot_finished) * 1000, 1)
        result["status_timing"] = {
            "scope": "manager.status; includes backend snapshot, not HTTP/bridge overhead",
            "snapshot_ms": round((snapshot_finished - started_at) * 1000, 1),
            "build_ms": build_ms,
            "total_ms": total_ms,
            "bridge_budget_ms": STATUS_BRIDGE_BUDGET_MS,
            "warn_at_ms": STATUS_BRIDGE_WARN_MS,
            "near_budget": total_ms >= STATUS_BRIDGE_WARN_MS,
            "over_budget": total_ms > STATUS_BRIDGE_BUDGET_MS,
            "modules_ms": snapshot.get("timings_ms") or {},
            "backend_snapshot_duration_ms": snapshot.get("snapshot_duration_ms"),
        }
        result["status_duration_ms"] = total_ms
        if total_ms > STATUS_BRIDGE_BUDGET_MS:
            result.setdefault("warnings", []).append(
                "status 本地测量 %.1f ms，超过 %s ms 桥接预算；不要据此直接改为异步/cache" % (
                    total_ms, STATUS_BRIDGE_BUDGET_MS
                )
            )
        elif total_ms >= STATUS_BRIDGE_WARN_MS:
            result.setdefault("warnings", []).append(
                "status 本地测量 %.1f ms，接近 %s ms 桥接预算" % (total_ms, STATUS_BRIDGE_BUDGET_MS)
            )
        result["warnings"] = list(dict.fromkeys(result.get("warnings") or []))
        return result

    def feature_status(self, feature_id):
        self._feature(feature_id)
        result = self.status()
        for item in result["features"]:
            if item["id"] == feature_id:
                out = dict(item)
                out["ok"] = True
                out["app_id"] = APP_ID
                out["runtime_enabled"] = result["runtime_enabled"]
                out["auto_restore_enabled"] = result["auto_restore_enabled"]
                out["updated_at"] = result["updated_at"]
                out["parking_gate"] = result.get("parking_gate")
                out["uninstall_pending"] = result.get("uninstall_pending")
                out["status_timing"] = result.get("status_timing")
                return out
        raise ManagerError("feature status missing")

    def _apply_one(self, feature_id, *, side=None):
        if self._uninstall_requested():
            return {
                "ok": False, "code": "uninstall_requested", "action": "apply",
                "feature_id": feature_id, "applied": False,
                "message": "检测到卸载标记，worker 到安全边界后退出，未启动新的应用操作",
            }, {}
        status = self.status()
        item = next((x for x in status["features"] if x["id"] == feature_id), None)
        if item is None:
            raise ManagerError("功能清单中没有这个 ID: %s" % feature_id)
        if not item["can_apply"]:
            return {
                "ok": False,
                "code": item.get("apply_block_code") or "apply_blocked",
                "action": "apply",
                "feature_id": feature_id,
                "applied": False,
                "message": item.get("apply_block_reason") or "当前不允许应用",
                "feature": item,
            }, status
        feature = self._feature(feature_id)
        kind, target, error = parse_binding(feature)
        if error:
            return {
                "ok": False, "code": error, "action": "apply",
                "feature_id": feature_id, "applied": False,
                "message": "运行时绑定无效", "feature": item,
            }, status
        module_result = self.backend.apply_feature(kind, target, side=side)
        after = self.status()
        after_item = next(x for x in after["features"] if x["id"] == feature_id)
        final_ok = bool(module_result.get("ok")) and after_item["runtime_state"] == "on"
        out = {
            "ok": final_ok,
            "code": "ok" if final_ok else "apply_failed",
            "action": "apply",
            "feature_id": feature_id,
            "applied": final_ok,
            "module_result": module_result,
            "feature": after_item,
            "message": module_result.get("msg") or ("已应用" if final_ok else "应用未达到预期状态"),
        }
        return out, after

    def _revert_one(self, feature_id):
        if self._uninstall_requested():
            return {
                "ok": False, "code": "uninstall_requested", "action": "revert",
                "feature_id": feature_id, "reverted": False,
                "message": "检测到卸载标记，worker 到安全边界后退出，未启动新的回滚操作",
            }, {}
        status = self.status()
        item = next((x for x in status["features"] if x["id"] == feature_id), None)
        if item is None:
            raise ManagerError("功能清单中没有这个 ID: %s" % feature_id)
        if not item["can_revert"]:
            return {
                "ok": False,
                "code": item.get("revert_block_code") or "revert_blocked",
                "action": "revert",
                "feature_id": feature_id,
                "reverted": False,
                "message": item.get("revert_block_reason") or "当前不允许回滚",
                "feature": item,
            }, status
        effects = list(item.get("revert_effects") or [])
        feature = self._feature(feature_id)
        kind, target, error = parse_binding(feature)
        if error:
            return {
                "ok": False, "code": error, "action": "revert",
                "feature_id": feature_id, "reverted": False,
                "message": "运行时绑定无效", "feature": item,
            }, status
        module_result = self.backend.revert_feature(kind, target)
        after = self.status()
        after_item = next(x for x in after["features"] if x["id"] == feature_id)
        final_ok = bool(module_result.get("ok")) and after_item["runtime_state"] == "off"
        out = {
            "ok": final_ok,
            "code": "ok" if final_ok else "revert_failed",
            "action": "revert",
            "feature_id": feature_id,
            "reverted": final_ok,
            "module_result": module_result,
            "feature": after_item,
            "cascade_effects": effects,
            "message": module_result.get("msg") or ("已回滚" if final_ok else "回滚未达到预期状态"),
        }
        if effects:
            out["message"] = (out.get("message") or "") + "；联动回滚: " + ", ".join(effects)
        return out, after

    def apply(self, feature_id):
        out, _ = self._apply_one(feature_id)
        return out

    def revert(self, feature_id):
        out, _ = self._revert_one(feature_id)
        return out

    def toggle(self, feature_id, target=None):
        self._feature(feature_id)
        status = self.status()
        item = next(x for x in status["features"] if x["id"] == feature_id)
        if target == "on":
            if item["runtime_state"] == "on":
                return {"ok": True, "code": "already_on", "action": "toggle", "feature_id": feature_id,
                        "message": "该功能已启用", "feature": item}
            return self.apply(feature_id)
        if target == "off":
            if item["runtime_state"] == "off":
                return {"ok": True, "code": "already_off", "action": "toggle", "feature_id": feature_id,
                        "message": "该功能未启用", "feature": item}
            return self.revert(feature_id)
        if item["runtime_state"] == "on":
            return self.revert(feature_id)
        return self.apply(feature_id)

    def restore(self, arg):
        if arg != "confirm":
            return {
                "ok": False,
                "code": "confirmation_required",
                "action": "restore",
                "message": "手动恢复需要 confirm 参数；不会在开机时自动执行",
            }
        if self._uninstall_requested():
            return {
                "ok": False,
                "code": "uninstall_requested",
                "action": "restore",
                "manual": True,
                "results": [],
                "skipped": [],
                "message": "检测到卸载标记，未启动手动恢复",
            }
        gate = self._parking_gate_now()
        if gate.get("ok") is not True:
            return {
                "ok": False,
                "code": "park_required",
                "action": "restore",
                "manual": True,
                "parking_gate": gate,
                "results": [],
                "skipped": [],
                "message": "恢复被硬性挡位门控阻止：%s" % (gate.get("reason") or "需 P 挡且车速为 0"),
            }
        status = self.status()
        pending = set(status["pending_restore"])
        safe_order = [
            fid for fid in self._restore_order()
            if self.by_id[fid].get("manual_restore_safe") is True
            and fid not in A_ZONE_EXCLUDED_FROM_MANUAL_RESTORE
        ]
        results = []
        skipped = []
        aborted = None
        final_gate = gate
        for fid in safe_order:
            if self._uninstall_requested():
                aborted = {
                    "code": "uninstall_requested",
                    "message": "检测到卸载标记，在功能 %s 之前停止恢复，等待当前 worker 安全退出" % fid,
                }
                break
            if fid not in pending:
                continue
            current = self.status()
            current_gate = current.get("parking_gate") if isinstance(current.get("parking_gate"), dict) else {}
            if current_gate.get("ok") is not True:
                final_gate = current_gate
                aborted = {
                    "code": "park_required",
                    "message": "恢复过程中挡位门控未通过：%s" % (current_gate.get("reason") or "需 P 挡且车速为 0"),
                }
                break
            item = next(x for x in current["features"] if x["id"] == fid)
            if not item["can_apply"]:
                skipped.append({"feature_id": fid, "reason": item.get("apply_block_reason") or "当前不允许应用"})
                continue
            side = None
            if fid == "sr":
                recorded = (self._snapshot().get("recorded") or {}).get("sr")
                side = int(recorded) if str(recorded).isdigit() and int(recorded) in (2, 3) else 2
            out, _ = self._apply_one(fid, side=side)
            results.append(out)
            if not out.get("ok"):
                skipped.append({"feature_id": fid, "reason": out.get("message") or "应用失败"})
        complete = all(r.get("ok") for r in results) and (bool(results) or not skipped) and aborted is None
        if aborted:
            code = aborted["code"]
        elif complete:
            code = "ok"
        else:
            code = "restore_partial"
        message = "已恢复记录的 B/C 区功能；EAP/A 区未自动恢复"
        if aborted:
            message += "；" + aborted["message"]
        return {
            "ok": complete,
            "code": code,
            "action": "restore",
            "manual": True,
            "results": results,
            "skipped": skipped,
            "aborted": aborted,
            "parking_gate": final_gate,
            "excluded": status["recovery"]["excluded_from_manual_restore"],
            "message": message,
        }

    def run(self, action, arg=None):
        if action in ("apply", "revert", "subswitch-on", "subswitch-off"):
            if not arg:
                return {"ok": False, "code": "missing_feature_id", "message": "必须提供功能 ID"}, 2
            self._feature(arg)
            if action == "apply":
                return self.apply(arg), 0
            if action == "revert":
                return self.revert(arg), 0
            return self.toggle(arg, "on" if action == "subswitch-on" else "off"), 0
        if action in ("subswitch-toggle", "switch-toggle"):
            if not arg:
                return {"ok": False, "code": "missing_feature_id", "message": "必须提供功能 ID"}, 2
            self._feature(arg)
            return self.toggle(arg), 0
        if action in ("switch-status",):
            if not arg:
                return {"ok": False, "code": "missing_feature_id", "message": "必须提供功能 ID"}, 2
            return self.feature_status(arg), 0
        if action == "restore":
            return self.restore(arg), 0
        if action == "status":
            return self.status(), 0
        return {"ok": False, "code": "invalid_action", "action": action, "message": "未知 SZK 管理器动作"}, 2


QUEUE_ACTIONS = {
    "apply", "revert", "subswitch-on", "subswitch-off",
    "subswitch-toggle", "switch-toggle", "restore",
}
FEATURE_ACTIONS = {
    "apply", "revert", "subswitch-on", "subswitch-off",
    "subswitch-toggle", "switch-toggle",
}


def _data_dir():
    raw = os.environ.get("SZK_DATA_DIR", "").strip()
    if not raw:
        raise ManagerError("SZK_DATA_DIR is required")
    path = Path(raw)
    path.mkdir(parents=True, exist_ok=True)
    return path


@contextmanager
def _queue_lock():
    path = _data_dir() / "queue.lock"
    with path.open("a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _read_json(path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _atomic_json(path, data):
    tmp = path.with_name(".%s.tmp.%s" % (path.name, os.getpid()))
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def _job_path():
    return _data_dir() / "job.json"


def _cache_path():
    return _data_dir() / "status_cache.json"


def _uninstall_path():
    raw = os.environ.get("SZK_DATA_DIR", "").strip()
    if not raw:
        return None
    return Path(raw) / UNINSTALL_MARKER


def _read_uninstall_marker():
    path = _uninstall_path()
    if path is None or not path.is_file():
        return None
    data = _read_json(path)
    return data if isinstance(data, dict) else {"state": "active_job_preserved"}


def _uninstall_marker_exists():
    path = _uninstall_path()
    return bool(path is not None and path.is_file())


def _read_job():
    job = _read_json(_job_path())
    return job if isinstance(job, dict) else None


def _job_active(job):
    return bool(job) and job.get("state") in ("queued", "running")


def _pid_alive(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _job_summary(job):
    if not isinstance(job, dict):
        return None
    keys = (
        "id", "state", "action", "feature_id", "requested_at", "started_at",
        "finished_at", "message", "code", "worker_pid", "log",
    )
    return {key: job.get(key) for key in keys if key in job}


def _stale_job_unlocked():
    """Mark dead active jobs failed; caller must hold _queue_lock()."""
    job = _read_job()
    if not _job_active(job):
        return job
    pid = job.get("worker_pid")
    if pid and not _pid_alive(pid):
        job = dict(job)
        job.update(
            state="failed",
            code="worker_dead",
            message="后台执行进程已退出，未写入完成回执",
            finished_at=now_iso(),
        )
        _atomic_json(_job_path(), job)
        return job
    return job


def _uninstall_worker_exit_unlocked(final_state, code, message):
    """Record the worker safe-boundary exit; caller holds _queue_lock()."""
    path = _uninstall_path()
    if path is None or not path.is_file():
        return
    marker = _read_json(path)
    if not isinstance(marker, dict):
        marker = {"version": 1, "state": "active_job_preserved"}
    marker.update({
        "state": "worker_exited",
        "updated_at": now_iso(),
        "worker_exited_at": now_iso(),
        "worker_exit": {
            "job_id": marker.get("job_id"),
            "job_state": final_state,
            "code": code,
            "message": message,
        },
    })
    _atomic_json(path, marker)


def _run_uninstall():
    """on-uninstall hook: preserve DATA_DIR while a job is active.

    PlaidBox applies an 8 second timeout and ignores our exit code, so this
    decision must be quick and leave a persistent marker.  The already running
    worker (which executes from DATA_DIR/engine) observes the marker at a safe
    boundary and exits; new job starts are rejected.  With no active job the
    caller removes DATA_DIR after this function returns.
    """
    try:
        data_dir = _data_dir()
    except ManagerError as exc:
        return {"ok": False, "code": "data_dir_unavailable", "message": str(exc)}, 1
    with _queue_lock():
        job = _stale_job_unlocked()
        active = _job_active(job)
        if active:
            marker = {
                "version": 1,
                "state": "active_job_preserved",
                "requested_at": now_iso(),
                "data_dir": str(data_dir),
                "job_id": job.get("id"),
                "active_job": _job_summary(job),
                "patches_untouched": True,
                "message": "检测到活动 SZK job；保留 DATA_DIR 并写入持久卸载标记；worker 到安全边界后退出，禁止新 job。",
            }
            _atomic_json(_uninstall_path(), marker)
            return {
                "ok": True,
                "code": "uninstall_pending",
                "uninstall_state": "active_job_preserved",
                "remove_data_dir": False,
                "data_preserved": True,
                "patches_untouched": True,
                "active_job": _job_summary(job),
                "message": marker["message"],
            }, 0
        return {
            "ok": True,
            "code": "uninstall_idle_cleaned",
            "uninstall_state": "idle_cleaned",
            "remove_data_dir": True,
            "data_preserved": False,
            "removed_runtime_state": True,
            "patches_untouched": True,
            "active_job": None,
            "message": "无活动 SZK job；DATA_DIR 由卸载流程清理，车机补丁和 /home/tesla/.trs_state.json 保留。脚本运行的 worker 不依赖应用目录。",
            "data_dir": str(data_dir),
        }, 0


def _startup_cleanup():
    """Startup/upgrade check for a persisted uninstall marker.

    Runs under the same queue lock as job creation and uninstall.  A marker
    left after a worker has exited can be cleared for a reinstalled manager;
    an active marker or a still-active worker keeps the blocker.
    """
    try:
        data_dir = _data_dir()
    except ManagerError as exc:
        return {"ok": False, "code": "data_dir_unavailable", "message": str(exc)}, 1
    with _queue_lock():
        marker = _read_uninstall_marker()
        job = _stale_job_unlocked()
        marker_state = marker.get("state") if isinstance(marker, dict) else None
        marker_present = marker is not None
        job_active = _job_active(job)
        worker_pid = job.get("worker_pid") if isinstance(job, dict) else None
        worker_alive = _pid_alive(worker_pid) if worker_pid else False
        worker_active = job_active and (not worker_pid or worker_alive)
        decision = "no_marker"
        result = {
            "ok": True,
            "action": "startup",
            "uninstall_state": "none",
            "blocker": False,
            "cleaned": False,
            "cleared_marker": False,
            "cleared_job_state": False,
            "job": _job_summary(job),
            "worker_pid": worker_pid,
            "worker_alive": worker_alive,
            "worker_active": worker_active,
        }
        if marker_present:
            result["uninstall_state"] = marker_state or "unknown"
            result["blocker"] = True
            if marker_state == "worker_exited":
                if worker_active:
                    decision = "blocker_worker_active"
                    result["message"] = "卸载标记为 worker_exited，但仍有活动 worker；保留 blocker 等待退出"
                else:
                    marker_path = _uninstall_path()
                    job_path = _job_path()
                    try:
                        if marker_path is not None and marker_path.exists():
                            marker_path.unlink()
                            result["cleared_marker"] = True
                        if job_path.exists():
                            job_path.unlink()
                            result["cleared_job_state"] = True
                    except OSError as exc:
                        decision = "cleanup_failed"
                        result.update({
                            "ok": False,
                            "code": "startup_cleanup_failed",
                            "message": "启动清理 uninstall.json/job.json 失败: %s" % exc,
                        })
                    else:
                        decision = "cleared_worker_exited"
                        result.update({
                            "previous_uninstall_state": "worker_exited",
                            "uninstall_state": "none",
                            "blocker": False,
                            "cleaned": True,
                            "message": "worker_exited 且无活动 worker：已清理卸载标记和旧 job 状态，允许新操作",
                        })
            elif marker_state == "active_job_preserved":
                decision = "blocker_active_job_preserved"
                result["message"] = "marker 为 active_job_preserved；保留 blocker，等待 worker 退出"
            else:
                decision = "blocker_marker_unknown"
                result["message"] = "卸载标记状态未知；保留 blocker，避免误放行"
        else:
            result["message"] = "未发现卸载标记；启动检查完成"
        result["decision"] = decision
        # A small audit record survives marker/job cleanup and helps post-incident review.
        record = {
            "checked_at": now_iso(),
            "decision": decision,
            "uninstall_state_before": marker_state if marker_present else None,
            "job": _job_summary(job),
            "worker_pid": worker_pid,
            "worker_alive": worker_alive,
            "worker_active": worker_active,
            "cleared_marker": result["cleared_marker"],
            "cleared_job_state": result["cleared_job_state"],
            "blocker": result["blocker"],
            "cleaned": result["cleaned"],
            "message": result.get("message"),
        }
        try:
            _atomic_json(data_dir / "startup.json", record)
        except OSError:
            pass
        return result, 0 if result.get("ok") else 1


def _start_job(action, arg):
    """Validate and launch a detached manager operation. Returns quickly."""
    catalog_path = os.environ.get("SZK_CATALOG", str(DEFAULT_CATALOG))
    if action not in QUEUE_ACTIONS:
        return {"ok": False, "code": "invalid_action", "message": "该动作不进入后台队列"}, 2
    feature_id = None
    if action in FEATURE_ACTIONS:
        if not arg:
            return {"ok": False, "code": "missing_feature_id", "message": "必须提供功能 ID"}, 2
        feature_id = arg
        try:
            Manager(catalog_path, None)._feature(feature_id)
        except ManagerError as exc:
            return {"ok": False, "code": "unknown_feature", "feature_id": feature_id, "message": str(exc)}, 2
    elif action == "restore":
        if arg != "confirm":
            return {
                "ok": False, "code": "confirmation_required", "action": "restore",
                "message": "手动恢复需要 confirm 参数；不会在开机时自动执行",
            }, 2

    with _queue_lock():
        existing = _stale_job_unlocked()
        if _uninstall_marker_exists():
            marker = _read_uninstall_marker() or {}
            return {
                "ok": False, "code": "uninstall_pending", "action": action,
                "uninstall_state": "blocked_by_uninstall",
                "job": _job_summary(existing),
                "message": "检测到持久卸载标记，禁止启动新的 SZK 操作；等待当前 worker 在安全边界退出",
            }, 1
        if _job_active(existing):
            return {
                "ok": False, "code": "busy", "action": action, "job": _job_summary(existing),
                "message": "已有 SZK 后台操作在进行，请等待完成后重试",
            }, 1
        job_id = datetime.datetime.now().strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:10]
        jobs_dir = _data_dir() / "jobs"
        jobs_dir.mkdir(parents=True, exist_ok=True)
        log_path = jobs_dir / (job_id + ".log")
        job = {
            "id": job_id,
            "state": "queued",
            "action": action,
            "arg": arg,
            "feature_id": feature_id,
            "requested_at": now_iso(),
            "worker_pid": None,
            "log": str(log_path),
        }
        _atomic_json(_job_path(), job)
        try:
            with log_path.open("ab") as log:
                proc = subprocess.Popen(
                    [sys.executable, str(Path(__file__).resolve()), "__worker", job_id],
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=log,
                    start_new_session=True,
                    close_fds=True,
                    cwd=str(Path(__file__).resolve().parent),
                )
        except Exception as exc:  # noqa: BLE001
            job.update(
                state="failed", code="spawn_failed", message="无法启动后台执行进程：%s" % exc,
                finished_at=now_iso(),
            )
            _atomic_json(_job_path(), job)
            return {"ok": False, "code": "spawn_failed", "message": job["message"]}, 1
        job["worker_pid"] = proc.pid
        _atomic_json(_job_path(), job)
        return {
            "ok": True,
            "accepted": True,
            "action": action,
            "feature_id": feature_id,
            "job_id": job_id,
            "state": "queued",
            "job": _job_summary(job),
            "message": "已发送后台 SZK 操作；真实状态将在完成后刷新",
        }, 0


def _run_worker(job_id):
    """Detached worker entry: one job at a time, under the queue lock."""
    catalog_path = os.environ.get("SZK_CATALOG", str(DEFAULT_CATALOG))
    with _queue_lock():
        job = _read_job()
        if not job or job.get("id") != job_id:
            return 2
        if job.get("state") != "queued":
            return 2
        job = dict(job)
        job.update(state="running", started_at=now_iso())
        _atomic_json(_job_path(), job)
        action = job.get("action")
        arg = job.get("arg")
        canceled_at_start = _uninstall_marker_exists()

    result = None
    code = 1
    action_started = False
    if canceled_at_start:
        result = {
            "ok": False,
            "code": "uninstall_requested",
            "action": action,
            "message": "检测到持久卸载标记；worker 在开始执行前退出",
        }
    else:
        action_started = True
        try:
            from local_backend import LocalBackend
            backend = LocalBackend()
            manager = Manager(catalog_path, backend)
            result, code = manager.run(action, arg)
        except Exception as exc:  # noqa: BLE001
            result = {"ok": False, "code": "worker_error", "action": action, "message": str(exc)}
            code = 1

    try:
        with _queue_lock():
            latest = _read_job()
            if not latest or latest.get("id") != job_id:
                return 2
            latest = dict(latest)
            result = result if isinstance(result, dict) else {"ok": False, "message": "空结果"}
            marker_now = _uninstall_marker_exists()
            aborted = (not action_started) or result.get("code") == "uninstall_requested"
            final_state = "succeeded" if result.get("ok") else "failed"
            message = result.get("message") or ("完成" if result.get("ok") else "执行失败")
            if aborted:
                final_state = "canceled_by_uninstall"
                message += "；worker 在安全边界退出（卸载标记）"
            elif marker_now:
                message += "；检测到卸载标记，worker 在当前操作完成后退出，未启动后续操作"
            latest.update(
                state=final_state,
                code=result.get("code") or ("ok" if result.get("ok") else "failed"),
                message=message,
                result=result,
                finished_at=now_iso(),
                exit_code=code,
                uninstall_requested=marker_now,
                uninstall_state="worker_exited" if marker_now else None,
            )
            _atomic_json(_job_path(), latest)
            if marker_now:
                _uninstall_worker_exit_unlocked(final_state, latest.get("code") or "", message)
    except Exception:  # noqa: BLE001
        return 1
    return 0 if result.get("ok") else 1


def _cached_status(backend, backend_error=None):
    """Fresh status when idle; cached status while a background job runs."""
    catalog_path = os.environ.get("SZK_CATALOG", str(DEFAULT_CATALOG))
    try:
        with _queue_lock():
            job = _stale_job_unlocked()
    except ManagerError:
        job = _read_job()
    if _job_active(job) and _pid_alive(job.get("worker_pid") or 0):
        cached = _read_json(_cache_path())
        if isinstance(cached, dict) and cached.get("ok") is True:
            out = copy.deepcopy(cached)
        else:
            try:
                manager = Manager(catalog_path, None)
                out = manager.busy_placeholder(job)
            except ManagerError:
                out = {"ok": True, "runtime_enabled": True, "runtime_mode": "local",
                       "runtime_reason": "后台 SZK 操作进行中", "feature_count": 0,
                       "features": [], "warnings": ["后台操作进行中"]}
        marker = _read_uninstall_marker()
        out["job"] = _job_summary(job)
        out["busy"] = True
        out["status_stale"] = True
        out["uninstall_pending"] = marker is not None
        out["uninstall_state"] = (marker or {}).get("state") if isinstance(marker, dict) else None
        return out, 0

    try:
        manager = Manager(catalog_path, backend, backend_error=backend_error)
        result = manager.status()
    except ManagerError as exc:
        return {"ok": False, "code": "manager_error", "message": str(exc)}, 1
    if job:
        result["job"] = _job_summary(job)
    result["busy"] = False
    result["status_stale"] = False
    result["uninstall_pending"] = _uninstall_marker_exists()
    result["uninstall_state"] = (_read_uninstall_marker() or {}).get("state") if result["uninstall_pending"] else None
    try:
        cache = copy.deepcopy(result)
        cache.pop("job", None)
        cache["busy"] = False
        cache["status_stale"] = False
        _atomic_json(_cache_path(), cache)
    except OSError:
        pass
    try:
        _atomic_json(_data_dir() / "status-timing.json", {
            "measured_at": now_iso(),
            "status_timing": result.get("status_timing"),
            "errors": result.get("errors") or [],
            "warnings": result.get("warnings") or [],
        })
    except (OSError, ManagerError):
        pass
    return result, 0


def _cached_feature_status(feature_id):
    catalog_path = os.environ.get("SZK_CATALOG", str(DEFAULT_CATALOG))
    try:
        Manager(catalog_path, None)._feature(feature_id)
    except ManagerError as exc:
        return {"ok": False, "code": "unknown_feature", "feature_id": feature_id, "message": str(exc)}, 2
    backend = None
    backend_error = None
    try:
        from local_backend import LocalBackend
        backend = LocalBackend()
    except Exception as exc:  # noqa: BLE001
        backend_error = str(exc)
    result, code = _cached_status(backend, backend_error)
    if not result.get("ok"):
        return result, code
    item = next((x for x in result.get("features", []) if x.get("id") == feature_id), None)
    if item is None:
        return {"ok": False, "code": "unknown_feature", "message": "功能状态缺失"}, 1
    out = dict(item)
    out.update({
        "ok": True,
        "app_id": APP_ID,
        "runtime_enabled": result.get("runtime_enabled"),
        "job": result.get("job"),
        "busy": result.get("busy"),
        "status_stale": result.get("status_stale"),
        "parking_gate": result.get("parking_gate"),
        "uninstall_pending": result.get("uninstall_pending"),
        "status_timing": result.get("status_timing"),
    })
    return out, 0


def run_cli(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print(json.dumps({"ok": False, "code": "missing_action", "message": "需要 status/apply/revert/restore"}, ensure_ascii=False))
        return 2
    action = argv[0]
    arg = argv[1] if len(argv) > 1 else None
    catalog_path = os.environ.get("SZK_CATALOG", str(DEFAULT_CATALOG))

    if action == "__worker":
        if not arg:
            return 2
        return _run_worker(arg)

    if action == "__uninstall":
        result, code = _run_uninstall()
        print(json.dumps(result, ensure_ascii=False))
        return code

    if action == "__startup":
        result, code = _startup_cleanup()
        print(json.dumps(result, ensure_ascii=False))
        return code

    if action in QUEUE_ACTIONS:
        result, code = _start_job(action, arg)
        print(json.dumps(result, ensure_ascii=False))
        return code

    if action == "switch-status":
        result, code = _cached_feature_status(arg or "")
        print(json.dumps(result, ensure_ascii=False))
        return code

    if action == "status":
        if not arg and len(argv) == 1:
            backend = None
            backend_error = None
            try:
                from local_backend import LocalBackend
                backend = LocalBackend()
            except Exception as exc:  # noqa: BLE001
                backend_error = str(exc)
            result, code = _cached_status(backend, backend_error)
        else:
            # status with a feature id behaves like switch-status.
            result, code = _cached_feature_status(arg or "")
        print(json.dumps(result, ensure_ascii=False))
        return code

    result = {"ok": False, "code": "invalid_action", "action": action, "message": "未知 SZK 管理器动作"}
    print(json.dumps(result, ensure_ascii=False))
    return 2


if __name__ == "__main__":
    raise SystemExit(run_cli())
