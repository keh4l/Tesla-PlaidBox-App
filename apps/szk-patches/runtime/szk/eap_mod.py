#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Intel MCU2 无 EAP 模块 → 车机侧 DataValue 开关法启用 EAP（参考用户提供的
《EAP-无模块实现说明》, 2026-12-27, 固件 2026.26.200.11）。

不做任何证书 / .so / Secured Config 修改：
  1) sdv VAPI_autopilot 2（Enhanced，无模块时的关键值）
  2) 一组 EAP FEATURE_* 开关置位
  3) 常驻 keepalive 每 5 秒核对并写回（网关上报会回落到 Basic）
  4) 开机自启：挂在 /home/tesla/fixip.sh 末尾（车机重启后 /home 仍在）

故意不碰 FEATURE_fullSelfDriving 等 FSD 专属开关（实测会 DAS_autopilotState=Unavailable）。

子命令：
  --status / --apply / --revert / --install-autostart / --remove-autostart
"""
import os
import sys
import json
import argparse
import base64
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mcu_mod  # noqa: E402

EAP_DIR = "/home/thirdparty/eap-patch"
EAP_SH = EAP_DIR + "/eap-keepalive.sh"
EAP_CONF = EAP_DIR + "/eap.conf"
EAP_ORIG = EAP_DIR + "/original.properties"
EAP_LOG = EAP_DIR + "/eap.log"
EAP_PID = "/tmp/eap-keepalive.pid"
EAP_DISABLED = EAP_DIR + "/disabled"
FIXIP = "/home/tesla/fixip.sh"
HOOK_BEGIN = "# === eap-keepalive autostart (tesla-rootssh) ==="
HOOK_END = "# === end eap-keepalive autostart ==="
SDV = "/usr/local/bin/sdv"
LDVS = "/usr/local/bin/ldvs"

# AMD 2026.26.300.12: writing VAPI_autopilot triggers CarConfigChangeProcessRestarter.
# Patch only the exact known build; the library is stripped and exports restartProcess.
AMD30012_LIB = "/usr/tesla/UI/lib/libQtCarUtils.so.1.0.0"
# 独立副本：不与 B 区 summon 组的共享 /home/tesla/car-menu/libUtils.patch 混用
# （summon 组整份 cp 重置/回滚删副本时会动那份文件；EAP 补丁只是 restartProcess 首字节 c3）
AMD30012_COPY = "/home/tesla/car-menu/libUtils.eap.patch"
AMD30012_ORIG_SHA = "0f23fb29509982e93ddf5154e62deef08fbb36fe612ca1d5972e29c869e6d849"
AMD30012_PATCHED_SHA = "677d92e1b98523e7076478f5a71621f867171877a432b98a476e2fa6ad6d1fa1"
AMD30012_RESTART_OFF = 4704928  # 0x47caa0; symbol CarConfigChangeProcessRestarter::restartProcess at VMA 0x47daa0

# 必须保持的 EAP 开关（true/false 由 value 决定）
EAP_FEATURES = [
    ("FEATURE_dasLaneSupportSystemEnabled", "true"),
    ("FEATURE_dasDriveOnNavEnabled", "true"),
    ("FEATURE_dasDriveOnNavMapsOkay", "true"),
    ("FEATURE_enableTeslaLanePositionAlgo", "true"),
    ("FEATURE_useWayLaneProb", "true"),
    ("FEATURE_actuallySmartSummonEnabled", "true"),
    ("FEATURE_teslaAutoparkDisabled", "false"),
]
# 仅 AMD 300.12 需要：200.11 的车机授权是 Basic（ldvs 读到 VAPI_autopilotBase,Basic），
# 写 Enhanced 会被网关抹回并触发 CarConfigChangeProcessRestarter —— 就是 PR40 修掉的
# 重启循环；且 apply 的回读校验会在 200.11 上恒失败、把整个 EAP 回滚掉。只在 300.12 路径带。
EAP_FEATURES_AMD30012 = [
    ("VAPI_autopilotBase", "Enhanced"),
]
# 可选开关（eap.conf 打开才保持；默认关）
EAP_OPTIONAL = [
    ("no_confirm_ulc", "FEATURE_dasNoConfirmULCEnabled", "true"),
    ("speed_limit_from_signs", "FEATURE_enableSpeedLimitFromSigns", "true"),
]

# keepalive 脚本（纯 /bin/sh，无 bash-ism；车机 /bin/sh 是 busybox）
KEEPALIVE = """#!/bin/sh
# eap-keepalive.sh — 每 5 秒核对并保持 EAP 开关 / VAPI_autopilot（无模块时用）
# 由 tesla-rootssh 部署；不碰 FSD 专属开关，不改任何 /usr 文件。
D="%EAP_DIR%"
LOG="$D/eap.log"
CONF="$D/eap.conf"
ORIG="$D/original.properties"
PIDF="%EAP_PID%"
SDV="/usr/local/bin/sdv"
LDVS="/usr/local/bin/ldvs"
[ -f "$D/disabled" ] && exit 0

trim() {
  [ -f "$LOG" ] || return 0
  [ "$(wc -c < "$LOG" 2>/dev/null || echo 0)" -gt 200000 ] || return 0
  tail -200 "$LOG" > /tmp/eap.log.trim 2>/dev/null && cat /tmp/eap.log.trim > "$LOG" 2>/dev/null
}

record_orig() {
  [ -f "$ORIG" ] && return 0
  # 先写临时文件；只有真的读到内容才落盘（ldvs 读空时不能留下 0 字节的 original.properties，
  # 否则 revert 无法还原原值；每 5 秒的 keepalive 也会一直白写）
  _tmp="$ORIG.tmp"
  "$LDVS" 2>/dev/null | grep -E '^(VAPI_autopilot|FEATURE_[A-Za-z0-9_]+|GUI_actuallySmartSummonAvailable|GUI_useAutopark2),' \
      | while IFS=, read -r k v; do echo "$k=$v"; done > "$_tmp" 2>/dev/null
  if [ -s "$_tmp" ]; then mv "$_tmp" "$ORIG"; log "recorded original -> $ORIG ($(wc -l < "$ORIG") lines)"
  else rm -f "$_tmp" "$ORIG"; fi
}

log() { echo "$(date '+%m-%d %H:%M:%S') $*" >> "$LOG"; }

setdv() {  # key value
  cur=$("$LDVS" 2>/dev/null | grep -E "^$1," | head -1 | cut -d, -f2)
  [ "$cur" = "$2" ] && return 0
  "$SDV" "$1" "$2" >/dev/null 2>&1
}

# VAPI_autopilot 写 Enhanced 会触发 libQtCarUtils 的「配置变化 → 重启进程」
# (CarConfigChangeProcessRestarter)。车本身授权是 Basic（VAPI_autopilotBase=Basic）时
# 写进去又会被抹回，5 秒后 keepalive 再写 → 无限重启循环（issue #16：~19 秒一轮、
# 4 分 52 秒 16 次）。所以这里按退避重试，连续被抹回 5 次就停手并留日志。
VAPI_N="$D/.vapi.retry"     # 已写次数（连续被抹回）
VAPI_NEXT="$D/.vapi.next"   # 下次允许重写的时间（epoch 秒）
VAPI_GAVEUP="$D/.vapi.gaveup"

vapi_guard() {  # $1 = 当前读到的 VAPI_autopilot 值
  v=$1; n=$(cat "$VAPI_N" 2>/dev/null || echo 0); now=$(date +%s)
  next=$(cat "$VAPI_NEXT" 2>/dev/null || echo 0)
  case "$v" in
    Enhanced|SelfDriving|2|3)
      # 保持住了 Enhanced 且已过退避窗 → 清零重试计数（只认真正的稳定，不认刚写完那一下）
      if [ "$n" -gt 0 ] && [ "$now" -ge "$next" ]; then
        echo 0 > "$VAPI_N"; rm -f "$VAPI_NEXT" "$VAPI_GAVEUP"
        log "VAPI_autopilot 已保持 Enhanced，清零重试计数"
      fi
      return 0 ;;
  esac
  [ -f "$VAPI_GAVEUP" ] && return 0
  [ "$now" -lt "$next" ] && return 0    # 退避窗口内：先不写，避免又触发重启
  # 已经写过一次仍被回落：不再自动重写。对未知固件，重复写入会重复触发
  # CarConfigChangeProcessRestarter；需要人工检查固件适配后再重新 apply。
  if [ "$n" -ge 1 ]; then
    : > "$VAPI_GAVEUP"
    log "VAPI_autopilot 首次写入后仍被抹回 $v：停手，不再自动重写以避免 QtCar 重启循环"
    return 0
  fi
  "$SDV" VAPI_autopilot 2 >/dev/null 2>&1
  n=$((n + 1)); echo "$n" > "$VAPI_N"
  case "$n" in
    1) dly=30;; 2) dly=60;; 3) dly=120;; *) dly=300;;
  esac
  echo $((now + dly)) > "$VAPI_NEXT"
  log "set VAPI_autopilot 2 (was $v)；第 $n 次，${dly}s 后再试"
}

once() {
  record_orig
  # 1) VAPI_autopilot：Enhanced / SelfDriving 不动，其它写 Enhanced(2)（带退避）
  v=$("$LDVS" 2>/dev/null | grep -E '^VAPI_autopilot,' | head -1 | cut -d, -f2)
  vapi_guard "$v"
  # 2) 必选 EAP 开关
  for kv in %EAP_FEATURES%; do
    k=${kv%%=*}; val=${kv#*=}
    setdv "$k" "$val"
  done
  # 3) 可选开关（eap.conf 里 =true 才应用）
  if [ -f "$CONF" ]; then
    while IFS='=' read -r ck cv; do
      [ "$cv" = "true" ] || continue
      case "$ck" in
        no_confirm_ulc) setdv FEATURE_dasNoConfirmULCEnabled true;;
        speed_limit_from_signs) setdv FEATURE_enableSpeedLimitFromSigns true;;
      esac
    done < "$CONF"
  fi
  trim
}

case "$1" in
  --once) once ;;
  *)
    if [ -f "$PIDF" ]; then
      P=$(cat "$PIDF" 2>/dev/null)
      if [ -n "$P" ] && kill -0 "$P" 2>/dev/null; then exit 0; fi
    fi
    echo $$ > "$PIDF"
    while true; do
      [ -f "$D/disabled" ] && exit 0
      once
      sleep 5
    done ;;
esac
"""


def emit(o):
    print(json.dumps(o, ensure_ascii=False))


def ssh_ok(cmd, timeout=90):
    return mcu_mod.ssh_ok(cmd, timeout)


def tunnel_up():
    return mcu_mod.tunnel_up()


def _q(s):
    return "'" + s.replace("'", "'\\''") + "'"


def _b64(s):
    return base64.b64encode(s.encode("utf-8")).decode("ascii")


def _amd30012_prepare():
    """Patch and mount only the exact AMD 300.12 library; verify every stage."""
    xpin_state = EAP_DIR + "/.amd30012.xpin"
    cmd = (
        "H=$(sha256sum %s 2>/dev/null | awk '{print $1}'); "
        "if [ \"$H\" = '%s' ]; then "
        "mkdir -p /home/tesla/car-menu %s || exit 10; "
        "if [ \"$(sha256sum %s 2>/dev/null | awk '{print $1}')\" != '%s' ]; then "
        "cp -f %s %s || exit 11; "
        "printf '\\303' | dd of=%s bs=1 seek=%d conv=notrunc 2>/dev/null || exit 12; "
        "fi; "
        "elif [ \"$H\" != '%s' ]; then echo OTHER; exit 0; fi; "
        "C=$(sha256sum %s 2>/dev/null | awk '{print $1}'); "
        "[ \"$C\" = '%s' ] || { echo PATCH_COPY_BAD; exit 13; }; "
        "chmod 755 %s || exit 14; "
        "if [ ! -f %s ]; then X=$(cat /sys/kernel/security/xpin/enforce 2>/dev/null); "
        "case \"$X\" in 0|1) echo \"$X\" > %s;; esac; fi; "
        "echo 0 > /sys/kernel/security/xpin/enforce 2>/dev/null || exit 15; "
        "if ! awk -v t='%s' '$2==t{found=1} END{exit !found}' /proc/mounts; then "
        "mount --bind %s %s || exit 16; "
        "mount -o remount,bind,exec,nosuid,nodev %s 2>/dev/null || exit 17; fi; "
        "I=$(stat -c '%%d:%%i' %s 2>/dev/null); J=$(stat -c '%%d:%%i' %s 2>/dev/null); "
        "[ -n \"$I\" ] && [ \"$I\" = \"$J\" ] || { echo MOUNT_VERIFY_FAILED; exit 18; }; "
        "T=$(sha256sum %s 2>/dev/null | awk '{print $1}'); "
        "[ \"$T\" = '%s' ] || { echo TARGET_HASH_BAD; exit 19; }; echo AMD30012"
    ) % (AMD30012_LIB, AMD30012_ORIG_SHA, EAP_DIR, AMD30012_COPY, AMD30012_PATCHED_SHA,
         AMD30012_LIB, AMD30012_COPY, AMD30012_COPY, AMD30012_RESTART_OFF,
         AMD30012_PATCHED_SHA, AMD30012_COPY, AMD30012_PATCHED_SHA, AMD30012_COPY,
         xpin_state, xpin_state, AMD30012_LIB, AMD30012_COPY, AMD30012_LIB, AMD30012_LIB,
         AMD30012_LIB, AMD30012_COPY, AMD30012_LIB, AMD30012_PATCHED_SHA)
    ok, out, err = ssh_ok(cmd, timeout=60)
    return ok and (out or '').strip().endswith("AMD30012"), (out or err).strip()


def _amd30012_abort_prepare():
    """Undo a partial prepare: unmount only our copy and restore saved xpin state."""
    xpin_state = EAP_DIR + "/.amd30012.xpin"
    cmd = (
        "I=$(stat -c '%%d:%%i' %s 2>/dev/null); J=$(stat -c '%%d:%%i' %s 2>/dev/null); "
        "if [ -n \"$I\" ] && [ \"$I\" = \"$J\" ]; then "
        "n=0; while [ \"$n\" -lt 8 ] && [ \"$(stat -c '%%d:%%i' %s 2>/dev/null)\" = \"$I\" ]; do "
        "umount %s 2>/dev/null || umount -l %s 2>/dev/null || break; n=$((n+1)); done; fi; "
        "X=$(cat %s 2>/dev/null); case \"$X\" in 0|1) echo \"$X\" > /sys/kernel/security/xpin/enforce 2>/dev/null || exit 25;; esac; "
        "rm -f %s; R=$(sha256sum %s 2>/dev/null | awk '{print $1}'); "
        "[ \"$R\" = '%s' ] || { echo PREPARE_CLEANUP_VERIFY_FAILED; exit 26; }; echo PREPARE_CLEANUP_OK"
    ) % (AMD30012_LIB, AMD30012_COPY, AMD30012_LIB, AMD30012_LIB, AMD30012_LIB,
         xpin_state, AMD30012_COPY, AMD30012_LIB, AMD30012_ORIG_SHA)
    ok, out, err = ssh_ok(cmd, timeout=60)
    return ok and "PREPARE_CLEANUP_OK" in (out or ""), (out or err).strip()


def _amd30012_restore():
    """Remove the AMD restartProcess bind mount, restoring xpin only for AMD30012."""
    cmd = (
        "H=$(sha256sum %s 2>/dev/null | awk '{print $1}'); "
        "if [ \"$H\" = '%s' ]; then "
        "n=0; while awk -v t='%s' '$2==t{found=1} END{exit !found}' /proc/mounts; do "
        "umount '%s' 2>/dev/null || umount -l '%s' 2>/dev/null || break; "
        "n=$((n+1)); [ \"$n\" -gt 10 ] && break; done; "
        "rm -f %s; X=$(cat %s 2>/dev/null); case \"$X\" in 0|1) echo \"$X\" > /sys/kernel/security/xpin/enforce 2>/dev/null;; esac; rm -f %s; "
        "R=$(sha256sum %s 2>/dev/null | awk '{print $1}'); [ \"$R\" = '%s' ] || { echo RESTORE_VERIFY_FAILED; exit 20; }; "
        "echo AMD30012; else echo OTHER; fi"
    ) % (AMD30012_LIB, AMD30012_PATCHED_SHA, AMD30012_LIB, AMD30012_LIB, AMD30012_LIB, AMD30012_COPY,
         EAP_DIR + "/.amd30012.xpin", EAP_DIR + "/.amd30012.xpin", AMD30012_LIB, AMD30012_ORIG_SHA)
    ok, out, err = ssh_ok(cmd, timeout=60)
    return ok, (out or err).strip()


def _features_list(is_amd30012=False):
    return EAP_FEATURES + (EAP_FEATURES_AMD30012 if is_amd30012 else [])


def _features_str(is_amd30012=False):
    return " ".join("%s=%s" % (k, v) for k, v in _features_list(is_amd30012))


def _keepalive_rendered(is_amd30012=False):
    return (KEEPALIVE.replace("%EAP_DIR%", EAP_DIR)
            .replace("%EAP_PID%", EAP_PID)
            .replace("%EAP_FEATURES%", _features_str(is_amd30012)))


def status():
    if not tunnel_up():
        return {"ok": False, "msg": "本地执行环境不可用（需要车机 root）"}
    cmd = (
        "echo __B__;"
        "echo \"eapdir=$([ -d %s ] && echo yes || echo no)\";"
        "echo \"ka=$([ -f %s ] && echo yes || echo no)\";"
        "echo \"dis=$([ -f %s ] && echo yes || echo no)\";"
        "echo \"hook=$(grep -c '%s' %s 2>/dev/null || echo 0)\";"
        "echo \"pid=$(cat %s 2>/dev/null)\";"
        "P=$(cat %s 2>/dev/null); [ -n \"$P\" ] && kill -0 \"$P\" 2>/dev/null && echo running=yes || echo running=no;"
        "echo \"vapi=$(%s 2>/dev/null | grep -E '^VAPI_autopilot,' | head -1 | cut -d, -f2)\";"
        "echo \"summon=$(%s 2>/dev/null | grep -E '^GUI_actuallySmartSummonAvailable,' | head -1 | cut -d, -f2)\";"
        "echo \"autopark=$(%s 2>/dev/null | grep -E '^GUI_useAutopark2,' | head -1 | cut -d, -f2)\";"
        "echo \"vretry=$(cat %s/.vapi.retry 2>/dev/null)\";"
        "echo \"vgaveup=$([ -f %s/.vapi.gaveup ] && echo yes || echo no)\";"
        "echo \"vbase=$(%s 2>/dev/null | grep -E '^VAPI_autopilotBase,' | head -1 | cut -d, -f2)\";"
        "echo __E__"
    ) % (EAP_DIR, EAP_SH, EAP_DISABLED, "eap-keepalive", FIXIP,
         EAP_PID, EAP_PID, LDVS, LDVS, LDVS, EAP_DIR, EAP_DIR, LDVS)
    ok, o, e = ssh_ok(cmd, timeout=40)
    if not ok or "__B__" not in (o or ""):
        return {"ok": False, "msg": "读取车机状态失败：%s" % (e or "无输出")}
    body = o.split("__B__", 1)[1].split("__E__", 1)[0]
    d = {}
    for line in body.splitlines():
        if "=" in line:
            k, _, v = line.partition("=")
            d[k.strip()] = v.strip()
    vapi = (d.get("vapi") or "").strip()
    nretry = (d.get("vretry") or "").strip()
    flags = {
        "eap_dir": d.get("eapdir") == "yes",
        "eap_installed": d.get("ka") == "yes",
        "eap_running": d.get("running") == "yes",
        "eap_hook": (d.get("hook") or "0").strip() not in ("", "0"),
        "eap_disabled": d.get("dis") == "yes",
        "eap_enhanced": vapi in ("Enhanced", "SelfDriving", "2", "3"),
        "eap_summon": (d.get("summon") or "") == "true",
        "eap_autopark": (d.get("autopark") or "") == "true",
        # VAPI_autopilot 被网关反复抹回 → keepalive 已按退避停手（避免 QtCar 重启循环）
        "eap_vapi_gaveup": (d.get("vgaveup") or "") == "yes",
        "eap_vapi_retry": int(nretry) if nretry.isdigit() else 0,
    }
    out = {"ok": True, "flags": flags, "raw": d}
    if flags["eap_vapi_gaveup"]:
        out["msg"] = ("VAPI_autopilot 被网关反复抹回 Basic，keepalive 已按退避停手（写一次就会触发 "
                      "QtCar 重启，避免循环重启）。要彻底解决：先开 B 区 summon「配置变化不自动重启」"
                      "再重开 EAP，或直接停用 EAP。")
    return out


def _install_autostart_hook():
    """在 /home/tesla/fixip.sh 里确保存在 EAP keepalive 启动块（幂等）。

    注意：fixip.sh 末行是 `exit 0` —— 直接 `>>` 追加会落在 exit 0 之后永远执行不到，
    必须插在最后一个 `exit 0` 之前（用 awk 一行插入）。
    """
    block = (
        "%s\n"
        "# 不含 disabled 就拉起 eap-keepalive（无 EAP 模块 → sdv 开关法）\n"
        "if [ ! -f %s/disabled ] && [ -f %s ]; then\n"
        "  PID=$(cat %s 2>/dev/null)\n"
        "  if [ -z \"$PID\" ] || ! kill -0 \"$PID\" 2>/dev/null; then\n"
        "    setsid /bin/sh %s >>%s 2>&1 </dev/null &\n"
        "  fi\n"
        "fi\n"
        "%s"
        % (HOOK_BEGIN, EAP_DIR, EAP_SH, EAP_PID, EAP_SH, EAP_LOG, HOOK_END)
    )
    # awk：找到最后一行 exit 0，在它之前插入 block（block 通过 -v 传入，换行用 \n 转义）
    esc = block.replace("\\", "\\\\").replace("\n", "\\n").replace("'", "'\\''")
    cmd = (
        "if [ -f %s ] && grep -q '%s' %s; then echo already; "
        "else awk -v blk=%s '"
        "{ lines[NR]=$0; if ($0 ~ /^[ \\t]*exit 0[ \\t]*$/) last=NR } "
        "END { for(i=1;i<=NR;i++){ if(i==last) printf \"%%s\\n\", blk; print lines[i] } "
        "if(last==0) printf \"%%s\\n\", blk }' %s > /tmp/fixip.sh.new "
        "&& cat /tmp/fixip.sh.new > %s && rm -f /tmp/fixip.sh.new && echo inserted; fi"
        % (FIXIP, HOOK_BEGIN, FIXIP, _q(esc), FIXIP, FIXIP))
    ok, o, e = ssh_ok(cmd, timeout=30)
    return ok, (o or e).strip()


def _remove_autostart_hook():
    ok, o, e = ssh_ok(
        "if [ -f %s ]; then awk -v b='%s' -v e='%s' "
        "'$0==b{st=1;next} $0==e{st=0;next} st==0{print}' %s > /tmp/fixip.sh.tmp "
        "&& cat /tmp/fixip.sh.tmp > %s && rm -f /tmp/fixip.sh.tmp && echo removed; fi"
        % (FIXIP, HOOK_BEGIN, HOOK_END, FIXIP, FIXIP), timeout=30)
    return ok, (o or e).strip()


def apply(do_autostart=False):
    if not tunnel_up():
        return {"ok": False, "msg": "本地执行环境不可用（需要车机 root）"}
    steps = []

    # Detect the exact 300.12 library before any DataValue write. Other builds
    # require the separately validated summon no-restart patch as a prerequisite.
    is_amd30012, amd_detail = _amd30012_prepare()
    if not is_amd30012 and amd_detail != "OTHER":
        clean_ok, clean_detail = _amd30012_abort_prepare()
        return {"ok": False, "msg": "AMD 300.12 适配准备/校验失败，未写入 EAP：%s" % amd_detail,
                "steps": [{"step": "AMD 300.12 补丁校验", "ok": False, "detail": amd_detail},
                          {"step": "恢复 prepare 部分状态", "ok": clean_ok, "detail": clean_detail}]}
    if not is_amd30012:
        try:
            import car_patch
            guard = car_patch.status(["summon"])
            summon = guard.get("groups", {}).get("summon", {}) if guard.get("ok") else {}
        except Exception as exc:
            summon = {}
            guard_error = str(exc)
        else:
            guard_error = "无法读取 summon 状态"
        if summon.get("state") != "on" or not summon.get("mounted"):
            return {"ok": False,
                    "msg": "EAP 未启用：非 AMD 300.12 构建必须先确认 summon‘配置变化不自动重启’补丁已匹配并挂载",
                    "steps": [{"step": "summon 重启保护预检", "ok": False,
                               "detail": guard_error if not summon else
                                        "state=%s mounted=%s" % (summon.get("state"), summon.get("mounted"))}]}
        steps.append({"step": "summon 重启保护预检", "ok": True, "detail": "已匹配并挂载"})
    else:
        steps.append({"step": "AMD 300.12 重启补丁预检", "ok": True, "detail": "精确 SHA-256 与挂载回读通过"})
        # QtCarStartup also maps libQtCarUtils and is not covered by the
        # qtcar/qtcar-vehicle restarts below.  It starts before the bind mount
        # on a normal boot, so reload it now to pick up the patched restarter.
        ok, o, e = ssh_ok("sv restart qtcar-startup 2>/dev/null; sleep 5; echo restarted", timeout=45)
        steps.append({"step": "重启 qtcar-startup（加载 libQtCarUtils 补丁）",
                      "ok": ok, "detail": (o or e).strip()[-160:]})
        if not ok:
            _amd30012_restore()
            return {"ok": False, "msg": "重启 qtcar-startup 失败，已撤销 AMD 适配", "steps": steps}

    ka = _keepalive_rendered(is_amd30012)
    cmd = ("mkdir -p %s && printf '%%s' %s | base64 -d > %s && chmod 755 %s && "
           "rm -f %s %s/.vapi.retry %s/.vapi.next %s/.vapi.gaveup && "
           "printf '%%s' %s | base64 -d > %s && echo ok"
           % (EAP_DIR, _q(_b64(ka)), EAP_SH, EAP_SH, EAP_DISABLED,
              EAP_DIR, EAP_DIR, EAP_DIR,
              _q(_b64("# no_confirm_ulc=false\nspeed_limit_from_signs=false\n")), EAP_CONF))
    ok, o, e = ssh_ok(cmd, timeout=60)
    steps.append({"step": "写入 eap-keepalive.sh / eap.conf", "ok": ok and "ok" in (o or ""),
                  "detail": (o or e).strip()[-200:]})
    if not ok:
        if is_amd30012:
            _amd30012_restore()
            ssh_ok("sv start qtcar 2>/dev/null; sv start qtcar-vehicle 2>/dev/null", timeout=30)
        return {"ok": False, "msg": "写入 keepalive 失败：%s" % e, "steps": steps}

    if is_amd30012:
        ok, o, e = ssh_ok("sv stop qtcar 2>/dev/null; sv stop qtcar-vehicle 2>/dev/null; "
                          "sv force-stop qtcar 2>/dev/null; sv force-stop qtcar-vehicle 2>/dev/null; "
                          "sleep 2; echo stopped", timeout=30)
        steps.append({"step": "暂停 QtCar/QtCarVehicle", "ok": ok,
                      "detail": (o or e).strip()[-200:]})
        if not ok:
            _amd30012_restore()
            ssh_ok("sv start qtcar 2>/dev/null; sv start qtcar-vehicle 2>/dev/null", timeout=30)
            return {"ok": False, "msg": "暂停 QtCar 服务失败，已撤销 AMD 适配并尝试恢复服务", "steps": steps}

    # 先手动跑一轮 once（不启动常驻循环），保证立刻生效
    ok, o, e = ssh_ok(
        "/bin/sh %s --once >/dev/null 2>&1; "
        "%s 2>/dev/null | grep -E '^(VAPI_autopilot|VAPI_autopilotBase|FEATURE_dasLaneSupportSystemEnabled|"
        "FEATURE_dasDriveOnNavEnabled|FEATURE_dasDriveOnNavMapsOkay|FEATURE_enableTeslaLanePositionAlgo|"
        "FEATURE_useWayLaneProb|FEATURE_actuallySmartSummonEnabled|FEATURE_teslaAutoparkDisabled),' "
        % (EAP_SH, LDVS), timeout=90)
    got = {}
    for line in (o or "").splitlines():
        if "," in line:
            k, _, v = line.partition(",")
            got[k.strip()] = v.strip()
    expected = dict(_features_list(is_amd30012))
    expected["VAPI_autopilot"] = "Enhanced"
    applied_ok = all(got.get(k) == v for k, v in expected.items())
    steps.append({"step": "立即应用一轮（VAPI_autopilot / EAP 开关）", "ok": applied_ok,
                  "detail": "; ".join("%s=%s%s" % (k, got.get(k, "<missing>"),
                      " (expected %s)" % expected[k] if got.get(k) != expected[k] else "")
                      for k in sorted(expected))[-500:]})

    if not applied_ok:
        rollback = revert()
        return {"ok": False,
                "msg": "EAP DataValue 回读未达到目标值，已停止启动 keepalive 并执行回滚",
                "steps": steps, "rollback": rollback}

    # 启动常驻（setsid，不占 ssh 会话）。
    # 上面刚写了新脚本，但旧脚本起的常驻进程内存里还是旧逻辑（比如没有 VAPI 退避），
    # 遇到「进程还活着」不能只说 already —— 必须先杀掉旧进程再拉起，否则新版永不生效。
    ok, o, e = ssh_ok(
        "if [ -f %s ]; then echo disabled; exit 0; fi; "
        "P=$(cat %s 2>/dev/null); "
        "if [ -n \"$P\" ] && kill -0 \"$P\" 2>/dev/null; then kill \"$P\" 2>/dev/null; sleep 1; fi; "
        "rm -f %s; setsid /bin/sh %s >>%s 2>&1 </dev/null & sleep 1; "
        "P=$(cat %s 2>/dev/null); [ -n \"$P\" ] && kill -0 \"$P\" 2>/dev/null && echo launched || { echo launch_failed; exit 21; }"
        % (EAP_DISABLED, EAP_PID, EAP_PID, EAP_SH, EAP_LOG, EAP_PID), timeout=60)
    steps.append({"step": "重启 eap-keepalive 常驻（加载新脚本）",
                  "ok": "launched" in (o or ""),
                  "detail": (o or e).strip()[-200:]})

    if is_amd30012:
        import mcu_mod
        for svc in ("qtcar", "qtcar-vehicle"):
            ok, o, e = ssh_ok(("sv start %s 2>/dev/null || sv restart %s 2>/dev/null; " % (svc, svc)) +
                              mcu_mod._service_health_command(svc, initial_wait=3), timeout=60)
            healthy = ok and mcu_mod._service_is_running(o)
            steps.append({"step": "启动并稳定性验证 %s" % svc, "ok": healthy,
                          "detail": (o or e).strip()[-200:] or "服务未报告稳定 run 状态"})

    if is_amd30012:
        # The first write right after service start is often reverted once by
        # the settling config pipeline (QtCarStartup included).  Once services
        # are stable, clear the give-up markers and let the keepalive re-assert
        # VAPI_autopilot; wait long enough to observe it actually holds.
        okv, ov, ev = ssh_ok(
            "for i in 1 2; do rm -f %s/.vapi.gaveup %s/.vapi.retry %s/.vapi.next; sleep 35; "
            "V=$(%s 2>/dev/null | grep -E '^VAPI_autopilot,' | head -1 | cut -d, -f2); "
            "[ \"$V\" = Enhanced ] && break; done; echo VAPI=$V"
            % (EAP_DIR, EAP_DIR, EAP_DIR, LDVS), timeout=200)
        steps.append({"step": "AMD 300.12 保持 VAPI_autopilot=Enhanced",
                      "ok": okv and "VAPI=Enhanced" in (ov or ""),
                      "detail": (ov or ev).strip()[-120:]})

    if do_autostart:
        hok, hdet = _install_autostart_hook()
        steps.append({"step": "写开机自启钩子（fixip.sh）", "ok": hok,
                      "detail": hdet[:200]})

    ok2, o2, e2 = ssh_ok("%s 2>/dev/null | grep -E '^(VAPI_autopilot|GUI_actuallySmartSummonAvailable|GUI_useAutopark2),'"
                         % LDVS, timeout=40)
    steps.append({"step": "回读 VAPI/GUI", "ok": bool((o2 or "").strip()),
                  "detail": (o2 or e2).strip()[-200:]})

    bad = [s for s in steps if not s["ok"]]
    if bad:
        rollback = revert()
        return {"ok": False, "msg": "EAP 启用/服务稳定性验证失败，已执行回滚：%s"
                % ", ".join(s["step"] for s in bad), "steps": steps, "rollback": rollback}
    try:
        import trs_state
        trs_state.set_flag("eap", True)
    except Exception:
        pass
    return {"ok": True,
            "msg": "EAP 已启用（无模块·sdv 开关法）。keepalive 每 5 秒保持；车机重启后由 fixip.sh 自动拉起。",
            "steps": steps}


def revert():
    """停 keepalive、按 original.properties 还原、删启动钩子、留 disabled。"""
    if not tunnel_up():
        return {"ok": False, "msg": "本地执行环境不可用（需要车机 root）"}
    steps = []

    ok, o, e = ssh_ok(
        "P=$(cat %s 2>/dev/null); [ -n \"$P\" ] && kill \"$P\" 2>/dev/null; rm -f %s; echo stopped"
        % (EAP_PID, EAP_PID), timeout=30)
    steps.append({"step": "停止 eap-keepalive", "ok": ok, "detail": (o or e).strip()})

    # 还原原始值（VAPI_autopilot 的 ldvs 读出来是枚举名，sdv 写回要数值：Basic=4/Enhanced=2/SelfDriving=3）
    restore_sh = (
        "while IFS='=' read -r k v; do [ -n \"$k\" ] || continue; "
        "if [ \"$k\" = VAPI_autopilot ]; then case \"$v\" in "
        "Basic) v=4;; Enhanced) v=2;; SelfDriving) v=3;; esac; fi; "
        "%s \"$k\" \"$v\" >/dev/null 2>&1 || exit 23; done < %s; echo restored"
        % (SDV, EAP_ORIG))
    ok, o, e = ssh_ok(
        "if [ -s %s ]; then %s; else echo NO_ORIG; exit 22; fi" % (EAP_ORIG, restore_sh), timeout=90)
    steps.append({"step": "还原 original.properties 原值", "ok": ok and "restored" in (o or ""), "detail": (o or e).strip()[-300:]})

    hok, hdet = _remove_autostart_hook()
    steps.append({"step": "移除开机自启钩子", "ok": hok, "detail": hdet[:200]})

    ok, o, e = ssh_ok("mkdir -p %s && : > %s && rm -f %s/.vapi.retry %s/.vapi.next %s/.vapi.gaveup "
                      "&& echo done" % (EAP_DIR, EAP_DISABLED, EAP_DIR, EAP_DIR, EAP_DIR), timeout=30)
    steps.append({"step": "置 disabled（哨兵）", "ok": ok, "detail": (o or e).strip()})

    rok, rdet = _amd30012_restore()
    steps.append({"step": "还原 AMD 300.12 QtCar 重启补丁", "ok": rok,
                  "detail": rdet[:200]})
    if "AMD30012" in rdet:
        ssh_ok("sv restart qtcar 2>/dev/null; sv restart qtcar-vehicle 2>/dev/null; echo restarted", timeout=30)

    bad = [s for s in steps if not s["ok"]]
    if not bad:
        try:
            import trs_state
            trs_state.set_flag("eap", False)
        except Exception:
            pass
    return {"ok": not bad,
            "msg": "EAP keepalive 已停用并还原原值" if not bad else "有步骤失败：%s" % ", ".join(s["step"] for s in bad),
            "steps": steps}


def reassert_vapi():
    """Let the running keepalive re-assert EAP after any later service restart.

    EAP's patch/features are installed early (A-zone gates depend on its
    libQtCarUtils guard), but later QtCar restarts during a restore can reset
    VAPI_autopilot to Basic and make keepalive give up.  Clear its retry
    markers and wait for a fresh write to hold.
    """
    if not tunnel_up():
        return {"ok": False, "msg": "本地执行环境不可用（需要车机 root）"}
    ok, out, err = ssh_ok(
        "for i in 1 2; do rm -f %s/.vapi.gaveup %s/.vapi.retry %s/.vapi.next; sleep 35; "
        "V=$(%s 2>/dev/null | grep -E '^VAPI_autopilot,' | head -1 | cut -d, -f2); "
        "[ \"$V\" = Enhanced ] && break; done; echo VAPI=$V"
        % (EAP_DIR, EAP_DIR, EAP_DIR, LDVS), timeout=200)
    passed = ok and "VAPI=Enhanced" in (out or "")
    return {"ok": passed,
            "msg": ("VAPI_autopilot=Enhanced 已保持" if passed else
                    "VAPI 未保持：" + (out or err or "").strip()[-160:])}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--revert", action="store_true")
    a = ap.parse_args()
    if a.status:
        emit(status())
    elif a.apply:
        emit(apply())
    elif a.revert:
        emit(revert())
    else:
        emit({"ok": False, "msg": "需要 --status / --apply / --revert 之一"})


if __name__ == "__main__":
    main()
