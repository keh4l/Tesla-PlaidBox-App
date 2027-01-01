#!/usr/bin/env python3
"""Head-unit local backend for the SZK manager.

All SZK shell commands execute on this head unit through the bundled runtime
modules with SZ_LOCAL=1. This module deliberately contains no SSH, SCP or
Tailscale transport.
"""
from __future__ import annotations

import os
import sys


class BackendError(Exception):
    pass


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

    def snapshot(self, group_ids):
        errors = []
        car = None
        mcu = None
        eap = None
        sr = None
        recorded = {}
        build_profile = "unknown"
        eap_guard = None

        def call(label, fn):
            try:
                return fn(), None
            except Exception as exc:  # noqa: BLE001
                errors.append({"module": label, "message": str(exc)})
                return None, str(exc)

        try:
            car = self.car_patch.status(list(group_ids))
            if not car.get("ok"):
                errors.append({"module": "car_patch", "message": car.get("msg") or "status failed"})
        except Exception as exc:  # noqa: BLE001
            errors.append({"module": "car_patch", "message": str(exc)})

        try:
            mcu = self.mcu_mod.status()
            if not mcu.get("ok"):
                errors.append({"module": "mcu", "message": mcu.get("msg") or "status failed"})
        except Exception as exc:  # noqa: BLE001
            errors.append({"module": "mcu", "message": str(exc)})

        try:
            eap = self.eap_mod.status()
            if not eap.get("ok"):
                errors.append({"module": "eap", "message": eap.get("msg") or "status failed"})
        except Exception as exc:  # noqa: BLE001
            errors.append({"module": "eap", "message": str(exc)})

        try:
            sr = self.sr_enhance.status()
            if not sr.get("ok"):
                errors.append({"module": "sr", "message": sr.get("msg") or "status failed"})
        except Exception as exc:  # noqa: BLE001
            errors.append({"module": "sr", "message": str(exc)})

        try:
            recorded = self.trs_state.get()
            if not isinstance(recorded, dict):
                recorded = {}
        except Exception as exc:  # noqa: BLE001
            errors.append({"module": "trs_state", "message": str(exc)})
            recorded = {}

        try:
            build_profile = self.car_patch._refresh_profile(["CG", "CV", "CU"])
            if not build_profile:
                build_profile = "unknown"
        except Exception as exc:  # noqa: BLE001
            errors.append({"module": "build_profile", "message": str(exc)})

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
            "errors": errors,
        }

    def _feature(self, kind, target, side):
        feature = {"kind": kind, "target": target, "side": side}
        return feature

    def apply_feature(self, kind, target=None, side=None):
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
