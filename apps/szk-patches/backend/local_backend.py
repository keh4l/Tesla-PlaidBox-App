#!/usr/bin/env python3
"""Head-unit local backend for the SZK manager.

All SZK shell commands execute on this head unit through the bundled runtime
modules with SZ_LOCAL=1. This module deliberately contains no SSH, SCP or
Tailscale transport.

Every mutation (apply/revert and therefore restore/toggle) is guarded by a
fresh local read of VAPI_shiftState and VAPI_vehicleSpeed using
/usr/local/bin/lv.  The gate fails closed on missing/malformed output and on
any non-P or non-zero speed value.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

LV_BIN = "/usr/local/bin/lv"
LV_TIMEOUT_SECONDS = 4.0
ZERO_SPEED_RE = re.compile(r"^[+-]?(?:0+(?:\.0+)?|\.0+)$")
UNINSTALL_MARKER = "uninstall.json"


class BackendError(Exception):
    pass


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _normalize(res, default_msg):
    if isinstance(res, dict):
        return res
    if isinstance(res, tuple) and len(res) == 2 and isinstance(res[0], list):
        steps, ok = res
        return {
            "ok": bool(ok),
            "msg": default_msg if ok else default_msg + "未完成，请查看步骤",
            "steps": steps,
        }
    if isinstance(res, list):
        ok = all(bool(item.get("ok", True)) for item in res if isinstance(item, dict))
        return {
            "ok": ok,
            "msg": default_msg if ok else default_msg + "有失败步骤",
            "steps": res,
        }
    return {"ok": bool(res), "msg": default_msg if res else default_msg + "失败"}


def parse_lv_value(raw):
    """Return the first meaningful lv output line, tolerating quoted values.

    Observed head-unit output is a quoted scalar (for example ``"P"`` or
    ``"0.000"``).  Whitespace, CR/LF and single/double wrapping quotes are
    accepted; empty or malformed output returns None so callers fail closed.
    """
    if raw is None:
        return None
    for line in str(raw).replace("\r", "\n").splitlines():
        value = line.strip()
        if not value:
            continue
        while len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1].strip()
        value = value.strip("'\"").strip()
        if value:
            return value
    return None


class ParkingGate:
    """Fail-closed P-gear + zero-speed check using the head-unit lv binary."""

    def __init__(self, lv_bin=LV_BIN, timeout=LV_TIMEOUT_SECONDS, runner=None):
        self.lv_bin = lv_bin
        self.timeout = timeout
        self.runner = runner or subprocess.run

    def _failure(self, reason_code, reason, shift=None, speed=None, started=None):
        return {
            "ok": False,
            "code": "park_required",
            "reason_code": reason_code,
            "shift": shift,
            "speed": speed,
            "reason": reason,
            "checked_at": now_iso(),
            "duration_ms": round((time.monotonic() - started) * 1000, 1) if started is not None else 0.0,
        }

    def _read(self, key):
        if not (os.path.isfile(self.lv_bin) and os.access(self.lv_bin, os.X_OK)):
            return None, "lv_missing", "缺少可执行的 %s" % self.lv_bin
        try:
            completed = self.runner(
                [self.lv_bin, key],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return None, "lv_timeout", "读取 %s 超时" % key
        except OSError as exc:
            return None, "lv_exec_error", "执行 %s 读取 %s 失败: %s" % (self.lv_bin, key, exc)
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()
            detail = detail[:160]
            return None, "lv_exit_error", "读取 %s 失败（exit %s）%s" % (
                key, completed.returncode, (": " + detail) if detail else ""
            )
        value = parse_lv_value(completed.stdout)
        if value is None:
            return None, "lv_empty_output", "读取 %s 返回空或格式无效" % key
        return value, None, None

    def check(self):
        started = time.monotonic()
        shift, error_code, reason = self._read("VAPI_shiftState")
        if error_code:
            return self._failure(error_code, reason, started=started)
        speed, error_code, reason = self._read("VAPI_vehicleSpeed")
        if error_code:
            return self._failure(error_code, reason, shift=shift, started=started)
        # Preserve the exact parsed values for diagnostics while comparing the
        # required P/zero forms strictly.
        if shift != "P":
            return self._failure(
                "shift_not_p", "当前挡位为 %s，需 P 挡" % (shift or "unknown"),
                shift=shift, speed=speed, started=started,
            )
        if not ZERO_SPEED_RE.fullmatch(speed):
            return self._failure(
                "speed_not_zero", "当前车速为 %s，需为 0" % (speed or "unknown"),
                shift=shift, speed=speed, started=started,
            )
        return {
            "ok": True,
            "code": "ok",
            "reason_code": "ok",
            "shift": shift,
            "speed": speed,
            "reason": "P 挡且车速为 0",
            "checked_at": now_iso(),
            "duration_ms": round((time.monotonic() - started) * 1000, 1),
        }


class LocalBackend:
    """Imports the packaged reference engine and calls it locally."""

    def __init__(self):
        if os.environ.get("SZ_LOCAL") != "1":
            raise BackendError("SZ_LOCAL=1 is required for head-unit execution")
        runtime_dir = os.environ.get("SZK_RUNTIME_DIR", "")
        if not runtime_dir or not os.path.isdir(runtime_dir):
            raise BackendError("SZK_RUNTIME_DIR is missing or not a directory")
        if runtime_dir not in sys.path:
            sys.path.insert(0, runtime_dir)
        try:
            import mcu_mod  # noqa: F401
            import car_patch  # noqa: F401
            import eap_mod  # noqa: F401
            import sr_enhance  # noqa: F401
            import trs_state  # noqa: F401
        except Exception as exc:  # pragma: no cover - depends on packaged runtime
            raise BackendError("cannot import packaged SZK runtime: %s" % exc) from exc
        self.mcu_mod = mcu_mod
        self.car_patch = car_patch
        self.eap_mod = eap_mod
        self.sr_enhance = sr_enhance
        self.trs_state = trs_state
        self._parking_gate = ParkingGate()

    def parking_gate(self):
        try:
            return self._parking_gate.check()
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "code": "park_required",
                "reason_code": "gate_exception",
                "shift": None,
                "speed": None,
                "reason": "挡位门控检查异常: %s" % exc,
                "checked_at": now_iso(),
                "duration_ms": 0.0,
            }

    def uninstall_requested(self):
        data_dir = os.environ.get("SZK_DATA_DIR", "").strip()
        if not data_dir:
            return False
        return (Path(data_dir) / UNINSTALL_MARKER).is_file()

    def _gate_block(self):
        gate = self.parking_gate()
        if gate.get("ok") is True:
            return None
        return {
            "ok": False,
            "code": "park_required",
            "parking_gate": gate,
            "msg": "操作被挡位门控阻止：%s" % (gate.get("reason") or "需 P 挡且车速为 0"),
            "steps": [],
        }

    def snapshot(self, group_ids):
        started_at = time.monotonic()
        timings = {}
        errors = []
        car = None
        mcu = None
        eap = None
        sr = None
        recorded = {}
        build_profile = "unknown"
        eap_guard = None
        gate = None

        def mark(label, started):
            timings[label] = round((time.monotonic() - started) * 1000, 1)

        t0 = time.monotonic()
        try:
            car = self.car_patch.status(list(group_ids))
            if not car.get("ok"):
                errors.append({"module": "car_patch", "message": car.get("msg") or "status failed"})
        except Exception as exc:  # noqa: BLE001
            errors.append({"module": "car_patch", "message": str(exc)})
        finally:
            mark("car_patch", t0)

        t0 = time.monotonic()
        try:
            mcu = self.mcu_mod.status()
            if not mcu.get("ok"):
                errors.append({"module": "mcu", "message": mcu.get("msg") or "status failed"})
        except Exception as exc:  # noqa: BLE001
            errors.append({"module": "mcu", "message": str(exc)})
        finally:
            mark("mcu", t0)

        t0 = time.monotonic()
        try:
            eap = self.eap_mod.status()
            if not eap.get("ok"):
                errors.append({"module": "eap", "message": eap.get("msg") or "status failed"})
        except Exception as exc:  # noqa: BLE001
            errors.append({"module": "eap", "message": str(exc)})
        finally:
            mark("eap", t0)

        t0 = time.monotonic()
        try:
            sr = self.sr_enhance.status()
            if not sr.get("ok"):
                errors.append({"module": "sr", "message": sr.get("msg") or "status failed"})
        except Exception as exc:  # noqa: BLE001
            errors.append({"module": "sr", "message": str(exc)})
        finally:
            mark("sr", t0)

        t0 = time.monotonic()
        try:
            recorded = self.trs_state.get()
            if not isinstance(recorded, dict):
                recorded = {}
        except Exception as exc:  # noqa: BLE001
            errors.append({"module": "trs_state", "message": str(exc)})
            recorded = {}
        finally:
            mark("trs_state", t0)

        t0 = time.monotonic()
        try:
            build_profile = self.car_patch._refresh_profile(["CG", "CV", "CU"])
            if not build_profile:
                build_profile = "unknown"
        except Exception as exc:  # noqa: BLE001
            errors.append({"module": "build_profile", "message": str(exc)})
        finally:
            mark("build_profile", t0)

        t0 = time.monotonic()
        try:
            ok, out, err = self.mcu_mod.ssh_ok(
                "sha256sum %s 2>/dev/null | awk '{print $1}'" % self.eap_mod.AMD30012_LIB,
                timeout=20,
            )
            got = (out or "").strip().split()[0] if ok and (out or "").strip() else ""
            eap_guard = got == self.eap_mod.AMD30012_PATCHED_SHA
            if not ok:
                errors.append({"module": "eap_guard", "message": (err or "sha256 check failed")})
        except Exception as exc:  # noqa: BLE001
            errors.append({"module": "eap_guard", "message": str(exc)})
        finally:
            mark("eap_guard", t0)

        t0 = time.monotonic()
        try:
            gate = self.parking_gate()
            if gate.get("ok") is not True:
                errors.append({
                    "module": "parking_gate",
                    "code": gate.get("reason_code"),
                    "message": gate.get("reason") or "parking gate failed",
                })
        except Exception as exc:  # noqa: BLE001
            gate = {
                "ok": False, "code": "park_required", "reason_code": "gate_exception",
                "shift": None, "speed": None, "reason": str(exc),
                "checked_at": now_iso(), "duration_ms": 0.0,
            }
            errors.append({"module": "parking_gate", "message": str(exc)})
        finally:
            mark("parking_gate", t0)

        snapshot_duration_ms = round((time.monotonic() - started_at) * 1000, 1)
        return {
            "runtime_available": True,
            "vehicle_state_observed": any(
                isinstance(item, dict) and item.get("ok") is True
                for item in (car, mcu, eap, sr)
            ),
            "build_profile": build_profile,
            "build_supported": build_profile == self.car_patch.PROFILE_AMD30012,
            "car_patch": car,
            "mcu": mcu,
            "eap": eap,
            "sr": sr,
            "recorded": recorded,
            "eap_guard": eap_guard,
            "parking_gate": gate,
            "errors": errors,
            "timings_ms": timings,
            "snapshot_duration_ms": snapshot_duration_ms,
        }

    def _feature(self, kind, target, side):
        feature = {"kind": kind, "target": target, "side": side}
        return feature

    def apply_feature(self, kind, target=None, side=None):
        blocked = self._gate_block()
        if blocked:
            return blocked
        try:
            if kind == "car_patch_group":
                if target not in self.car_patch.KINDS:
                    raise BackendError("unknown car_patch group: %s" % target)
                res = self.car_patch.apply_lib(target, restart=True)
            elif kind == "car_patch_noelon":
                res = self.car_patch.apply_noelon()
            elif kind == "sr":
                res = self.sr_enhance.apply(do_restart=True, side=int(side or 2))
            elif kind == "eap":
                # Remove any old fixip boot hook first: EAP recovery must stay under
                # this manager's manual confirmation policy, not the old USB flow.
                hook_ok, hook_detail = self.eap_mod._remove_autostart_hook()
                if not hook_ok:
                    return {
                        "ok": False,
                        "msg": "移除旧 EAP 启动钩子失败：%s" % ((hook_detail or "")[-200:]),
                        "steps": [],
                    }
                res = self.eap_mod.apply(do_autostart=False)
                res = _normalize(res, "EAP 启用")
                if isinstance(res, dict):
                    res.setdefault("steps", []).insert(
                        0,
                        {
                            "step": "清理旧 EAP 启动钩子",
                            "ok": True,
                            "detail": (hook_detail or "无旧钩子")[-200:],
                        },
                    )
            elif kind == "mcu":
                res = self.mcu_mod.apply()
            elif kind == "live":
                res = _normalize(
                    self.mcu_mod.apply_live(do_restart=True, defer_restart=False),
                    "实时哨兵启用",
                )
            elif kind == "webcam_full":
                res = self.mcu_mod.apply_webcam_full()
            elif kind == "noflash":
                res = self.mcu_mod.apply_noflash()
            else:
                raise BackendError("unsupported apply kind: %s" % kind)
            return _normalize(res, "SZK 应用")
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "msg": "SZK 执行异常：%s" % exc, "steps": []}

    def revert_feature(self, kind, target=None, side=None):
        blocked = self._gate_block()
        if blocked:
            return blocked
        try:
            if kind == "car_patch_group":
                if target not in self.car_patch.KINDS:
                    raise BackendError("unknown car_patch group: %s" % target)
                res = self.car_patch.revert_lib(target)
            elif kind == "car_patch_noelon":
                res = self.car_patch.revert_noelon()
            elif kind == "sr":
                res = self.sr_enhance.revert()
            elif kind == "eap":
                res = self.eap_mod.revert()
            elif kind == "mcu":
                res = self.mcu_mod.revert()
            elif kind == "live":
                res = _normalize(self.mcu_mod.revert_live(), "实时哨兵回滚")
            elif kind == "webcam_full":
                res = self.mcu_mod.revert_webcam_full()
            elif kind == "noflash":
                res = self.mcu_mod.revert_noflash()
            else:
                raise BackendError("unsupported revert kind: %s" % kind)
            return _normalize(res, "SZK 回滚")
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "msg": "SZK 执行异常：%s" % exc, "steps": []}
