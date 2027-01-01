#!/bin/bash
# AllPlay L4 companion control for PlaidBox.
#
# The script deliberately uses the upstream deploy tree unchanged. All paths
# below are either PlaidBox-owned or upstream AllPlay runtime paths. When
# ALLPLAY_TEST_ROOT is set (tests only), every writable path is moved below
# that temporary root so local verification never touches a vehicle.
set -u

PATH="${PATH:+$PATH:}/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
export PATH

APP_ID="tesla-plaidbox.allplay"
ROOT=""
if [ -n "${ALLPLAY_TEST_ROOT:-}" ]; then
    case "$ALLPLAY_TEST_ROOT" in
        /tmp/*|/private/tmp/*|/var/folders/*|/private/var/folders/*) ;;
        *)
            printf '%s\n' '{"ok":false,"message":"ALLPLAY_TEST_ROOT must be below a temporary directory"}'
            exit 1
            ;;
    esac
    ROOT="$ALLPLAY_TEST_ROOT"
fi

APP_DIR="/opt/games/usr/appstore/webapps/$APP_ID"
if [ -n "$ROOT" ] && [ -n "${PLAIDBOX_APP_DIR:-}" ]; then
    APP_DIR="$PLAIDBOX_APP_DIR"
fi
PAYLOAD="$APP_DIR/payload/allplay-tesla-deploy.tar.gz"
PAYLOAD_SHA_FILE="$APP_DIR/payload.sha256"
LV_BIN="/usr/local/bin/lv"
if [ -n "$ROOT" ] && [ -n "${ALLPLAY_TEST_LV_BIN:-}" ]; then
    LV_BIN="$ALLPLAY_TEST_LV_BIN"
fi
# Root-owned manager state. Do not put this in /opt/games/var/WebApp.<id>:
# PlaidBox's Chromium profile lives there and must remain writable by tesla.
DATA_DIR="$ROOT/opt/games/usr/appstore/var/$APP_ID"
MANAGER_DIR="$ROOT/run/allplay-manager"
LOCK_DIR="$DATA_DIR/control.lock"
STATE_FILE="$DATA_DIR/state.json"
PAUSED_MARKER="$DATA_DIR/user-stopped"
USER_STARTED_MARKER="$DATA_DIR/user-started"
UNINSTALL_MARKER="$DATA_DIR/uninstall.requested"
WORKER_PID_FILE="$MANAGER_DIR/worker.pid"
STOP_PENDING="$MANAGER_DIR/lifecycle-stop.pending"
WORKER_LOG="$DATA_DIR/worker.log"
CLEANUP_LOG="$ROOT/var/log/plaidbox-allplay-cleanup.log"
DEPLOY_DIR="$ROOT/tmp/allplay-tesla"
RUNTIME_DIR="$ROOT/run/allplay-tesla"
ALLPLAY_SERVICE="$RUNTIME_DIR/sv/allplay"
READY_FILE="$RUNTIME_DIR/ready"
RUNIT_RSV="$ROOT/run/runit/runsvdir"
RUNIT_MODES="$ROOT/etc/sv/run-modes"
PROC_MOUNTINFO="$ROOT/proc/self/mountinfo"
ROOTD_STATE_FILE="$ROOT/run/allplay-rootd.state"
SELF="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)/$(basename "${BASH_SOURCE[0]}")"
LOCK_HELD=0
PARK_REASON=""

now_iso() { date -u +%Y-%m-%dT%H:%M:%SZ; }

log_line() {
    mkdir -p "$DATA_DIR" 2>/dev/null || true
    printf '%s %s\n' "$(now_iso)" "$*" >> "$DATA_DIR/manager.log" 2>/dev/null || true
}

cleanup_log() {
    mkdir -p "$(dirname "$CLEANUP_LOG")" 2>/dev/null || true
    printf '%s %s\n' "$(now_iso)" "$*" >> "$CLEANUP_LOG" 2>/dev/null || true
}

json_error() {
    jq -n --arg msg "$1" --arg code "${2:-error}" \
        '{ok:false, code:$code, message:$msg}'
}

require_root() {
    if [ -z "$ROOT" ] && [ "$(id -u)" != "0" ]; then
        json_error "此操作需要 PlaidBox L4 的 root 权限" "root_required"
        return 1
    fi
}

lock_acquire() {
    local wait_s="${1:-15}" ticks=0 pid=""
    mkdir -p "$DATA_DIR" || return 1
    while ! mkdir "$LOCK_DIR" 2>/dev/null; do
        if [ -f "$LOCK_DIR/pid" ]; then
            IFS= read -r pid < "$LOCK_DIR/pid" || pid=""
            case "$pid" in
                ''|*[!0-9]*) ;;
                *)
                    if ! kill -0 "$pid" 2>/dev/null; then
                        rm -rf "$LOCK_DIR"
                        continue
                    fi
                    ;;
            esac
        fi
        ticks=$((ticks + 1))
        if [ "$ticks" -ge $((wait_s * 2)) ]; then
            return 1
        fi
        sleep 0.5
    done
    printf '%s\n' "$$" > "$LOCK_DIR/pid"
    LOCK_HELD=1
    return 0
}

lock_release() {
    if [ "$LOCK_HELD" = "1" ]; then
        rm -rf "$LOCK_DIR" 2>/dev/null || true
        LOCK_HELD=0
    fi
}

sha256_file() {
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$1" | awk '{print $1}'
    elif command -v shasum >/dev/null 2>&1; then
        shasum -a 256 "$1" | awk '{print $1}'
    else
        return 1
    fi
}

read_lv_value() {
    local key="$1" out=""
    [ -x "$LV_BIN" ] || return 1
    if command -v timeout >/dev/null 2>&1; then
        out="$(timeout -k 2 4 "$LV_BIN" "$key" 2>/dev/null)" || return 1
    else
        out="$("$LV_BIN" "$key" 2>/dev/null)" || return 1
    fi
    printf '%s' "$out" | tr -d '"\r' | awk 'NF { sub(/^[ \t]+/, ""); sub(/[ \t]+$/, ""); print; exit }'
}

# The AllPlay upstream Bluetooth guard uses the same park definition:
# VAPI_shiftState == P and VAPI_vehicleSpeed == 0.000. Fail closed when either
# value is unavailable. "Ready" itself has no confirmed read-only signal here;
# the UI separately reminds the user to confirm Ready before acting.
park_confirmed() {
    local shift speed
    PARK_REASON=""
    if [ ! -x "$LV_BIN" ]; then
        PARK_REASON="缺少 $LV_BIN"
        return 1
    fi
    if ! shift="$(read_lv_value VAPI_shiftState)"; then
        PARK_REASON="读取 VAPI_shiftState 失败"
        return 1
    fi
    if ! speed="$(read_lv_value VAPI_vehicleSpeed)"; then
        PARK_REASON="读取 VAPI_vehicleSpeed 失败"
        return 1
    fi
    case "$shift" in
        P) ;;
        *)
            PARK_REASON="当前挡位为 ${shift:-unknown}，未确认 P 挡"
            return 1
            ;;
    esac
    if ! awk -v s="$speed" 'BEGIN { exit !(s ~ /^[-+]?(0+([.]0+)?|[.]0+)$/) }' </dev/null; then
        PARK_REASON="当前车速为 ${speed:-unknown}，未确认静止"
        return 1
    fi
    return 0
}

state_field() {
    local key="$1" fallback="${2:-}"
    if [ -r "$STATE_FILE" ]; then
        jq -r --arg key "$key" --arg fallback "$fallback" \
            '.[$key] // $fallback' "$STATE_FILE" 2>/dev/null || printf '%s' "$fallback"
    else
        printf '%s' "$fallback"
    fi
}

state_write() {
    local phase="$1" err="${2:-}" desired="awaiting_user" tmp wp=""
    if [ -e "$PAUSED_MARKER" ]; then
        desired="stopped"
    elif [ -e "$USER_STARTED_MARKER" ]; then
        desired="running"
    fi
    mkdir -p "$DATA_DIR" || return 1
    if [ -r "$WORKER_PID_FILE" ]; then
        IFS= read -r wp < "$WORKER_PID_FILE" || wp=""
        case "$wp" in ''|*[!0-9]*) wp="" ;; esac
    fi
    err="$(printf '%s' "$err" | tr '\n' ' ' | cut -c1-600)"
    tmp="$STATE_FILE.tmp.$$"
    jq -n --arg phase "$phase" --arg desired "$desired" --arg err "$err" \
        --arg ts "$(now_iso)" --arg wp "$wp" \
        '{phase:$phase, desired:$desired, last_error:$err, updated_at:$ts,
          worker_pid:($wp|tonumber? // 0)}' > "$tmp" \
        && mv -f "$tmp" "$STATE_FILE"
}

sv_cmd() {
    local bin=""
    bin="$(command -v sv 2>/dev/null || true)"
    if [ -z "$bin" ] && [ -x /usr/bin/sv ]; then bin=/usr/bin/sv; fi
    if [ -z "$bin" ] && [ -x /bin/sv ]; then bin=/bin/sv; fi
    [ -n "$bin" ] || return 127
    "$bin" "$@"
}

sv_first_line() {
    local out=""
    out="$(sv_cmd status "$ALLPLAY_SERVICE" 2>/dev/null || true)"
    printf '%s\n' "$out" | head -n 1
}

sv_running() {
    case "$(sv_first_line)" in
        run:*) return 0 ;;
        *) return 1 ;;
    esac
}

READY_PIDS=()
load_ready_pids() {
    READY_PIDS=()
    [ -r "$READY_FILE" ] || return 1
    local rootd usb rx view
    IFS=' ' read -r rootd usb rx view < "$READY_FILE" || return 1
    for p in "$rootd" "$usb" "$rx" "$view"; do
        case "$p" in ''|*[!0-9]*) return 1 ;; esac
        [ "$p" -gt 1 ] || return 1
        READY_PIDS+=("$p")
    done
    return 0
}

ready_pids_alive() {
    load_ready_pids || return 1
    local p
    for p in "${READY_PIDS[@]}"; do
        kill -0 "$p" 2>/dev/null || return 1
    done
    return 0
}

runtime_ready() {
    sv_running && ready_pids_alive
}

worker_alive() {
    local pid=""
    [ -r "$WORKER_PID_FILE" ] || return 1
    IFS= read -r pid < "$WORKER_PID_FILE" || return 1
    case "$pid" in ''|*[!0-9]*) return 1 ;; esac
    kill -0 "$pid" 2>/dev/null
}

request_va_block_off() {
    local i=0 ver="" bt="" hotspot="" pending="" hci="" role="" wifi="" block=""
    if [ ! -x "$DEPLOY_DIR/bin/allplay-rootd" ]; then
        return 0
    fi
    if ! runtime_ready; then
        if ! sv_running || [ ! -S "$ROOT/run/allplay-rootd.sock" ]; then
            return 0
        fi
    fi
    if command -v timeout >/dev/null 2>&1; then
        timeout -k 2 8 "$DEPLOY_DIR/bin/allplay-rootd" --request va-block off >/dev/null 2>&1 || {
            log_line "va-block off request failed; continuing with service stop"
            return 1
        }
    else
        "$DEPLOY_DIR/bin/allplay-rootd" --request va-block off >/dev/null 2>&1 || {
            log_line "va-block off request failed; continuing with service stop"
            return 1
        }
    fi
    # Upstream rootd writes the resulting switch state after restoring hosts
    # and the OTA task guard (including a possible odin-engine restart). Wait
    # for that confirmation so stopping AllPlay does not leave the guard on.
    if [ -r "$ROOTD_STATE_FILE" ]; then
        while [ "$i" -lt 40 ]; do
            read -r ver bt hotspot pending hci role wifi block _ < "$ROOTD_STATE_FILE" 2>/dev/null || true
            if [ "$block" = "0" ]; then
                return 0
            fi
            i=$((i + 1))
            sleep 0.5
        done
        log_line "va-block off was not confirmed before the service stop"
        return 1
    fi
    return 0
}

stop_allplay_runtime() {
    local i=0
    # The guard is enabled by default when upstream rootd starts. Ask it to
    # restore the original OTA task and hosts override before terminating it;
    # its SIGTERM shutdown path does not call rootd_rebootguard_set(false).
    request_va_block_off || true
    if [ -d "$ALLPLAY_SERVICE" ] || [ -d "$RUNTIME_DIR" ]; then
        sv_cmd -w 20 stop "$ALLPLAY_SERVICE" >/dev/null 2>&1 || true
    fi
    while ready_pids_alive; do
        i=$((i + 1))
        [ "$i" -ge 40 ] && break
        sleep 0.25
    done
    if sv_running || ready_pids_alive; then
        sv_cmd -w 10 force-stop "$ALLPLAY_SERVICE" >/dev/null 2>&1 || true
        i=0
        while sv_running || ready_pids_alive; do
            i=$((i + 1))
            [ "$i" -ge 40 ] && break
            sleep 0.25
        done
    fi
    if sv_running || ready_pids_alive; then
        return 1
    fi
    return 0
}

ensure_deployment() {
    local expected actual stage new sub
    [ -r "$PAYLOAD_SHA_FILE" ] || { log_line "missing payload.sha256"; return 1; }
    IFS= read -r expected < "$PAYLOAD_SHA_FILE" || expected=""
    expected="$(printf '%s' "$expected" | tr -d ' \t\r\n')"
    case "$expected" in
        *[!0-9a-f]*|'') log_line "invalid payload.sha256"; return 1 ;;
    esac
    [ "${#expected}" -eq 64 ] || { log_line "invalid payload.sha256 length"; return 1; }
    [ -f "$PAYLOAD" ] || { log_line "payload archive missing: $PAYLOAD"; return 1; }
    actual="$(sha256_file "$PAYLOAD")" || { log_line "no SHA-256 tool available"; return 1; }
    [ "$actual" = "$expected" ] || {
        log_line "payload SHA-256 mismatch: expected=$expected actual=$actual"
        return 1
    }
    if [ -f "$DEPLOY_DIR/.package-sha256" ] && \
       [ "$(tr -d ' \t\r\n' < "$DEPLOY_DIR/.package-sha256" 2>/dev/null || true)" = "$expected" ] && \
       [ -x "$DEPLOY_DIR/restart_media.sh" ] && [ -x "$DEPLOY_DIR/bin/allplay-rootd" ]; then
        return 0
    fi
    if ! stop_allplay_runtime; then
        log_line "cannot stop the old AllPlay runtime before replacing files"
        return 1
    fi
    mkdir -p "$(dirname "$DEPLOY_DIR")" || return 1
    stage="$(mktemp -d "${DEPLOY_DIR}.stage.XXXXXX")" || return 1
    if ! tar -xzf "$PAYLOAD" -C "$stage" >/dev/null 2>&1; then
        log_line "failed to extract $PAYLOAD"
        rm -rf "$stage"
        return 1
    fi
    new="$stage/allplay-tesla"
    if [ ! -x "$new/restart_media.sh" ] || [ ! -x "$new/bin/allplay-rootd" ] || \
       [ ! -f "$new/inject/allplay_sched4.so" ]; then
        log_line "payload archive has an unexpected layout"
        rm -rf "$stage"
        return 1
    fi
    for sub in phone-state wired-pair; do
        if [ -e "$DEPLOY_DIR/$sub" ]; then
            if ! cp -a "$DEPLOY_DIR/$sub" "$new/$sub"; then
                log_line "failed to preserve $sub across the update"
                rm -rf "$stage"
                return 1
            fi
        fi
    done
    printf '%s\n' "$expected" > "$new/.package-sha256"
    rm -rf "$DEPLOY_DIR" || { rm -rf "$stage"; return 1; }
    if ! mv "$new" "$DEPLOY_DIR"; then
        log_line "failed to move the extracted deployment into $DEPLOY_DIR"
        rm -rf "$stage"
        return 1
    fi
    rm -rf "$stage"
    log_line "deployed AllPlay package $expected"
    return 0
}

run_restart_media() {
    if command -v timeout >/dev/null 2>&1; then
        timeout -k 5 150 "$DEPLOY_DIR/restart_media.sh" >> "$WORKER_LOG" 2>&1
    else
        "$DEPLOY_DIR/restart_media.sh" >> "$WORKER_LOG" 2>&1
    fi
}

worker_start() {
    local force="${1:-0}" remember_user="${2:-0}" rc=0
    if [ -e "$UNINSTALL_MARKER" ]; then
        log_line "start skipped: uninstall cleanup is pending"
        return 1
    fi
    if [ -e "$PAUSED_MARKER" ]; then
        state_write stopped ""
        log_line "start skipped: user-stopped marker is present"
        return 0
    fi
    if [ "$force" != "1" ] && runtime_ready; then
        if [ "$remember_user" = "1" ]; then
            mkdir -p "$DATA_DIR" 2>/dev/null || true
            : > "$USER_STARTED_MARKER"
        fi
        state_write running ""
        return 0
    fi
    if ! park_confirmed; then
        state_write park_required "$PARK_REASON"
        log_line "start skipped: park check failed ($PARK_REASON)"
        return 1
    fi
    state_write starting ""
    if [ "$force" = "1" ]; then
        if ! stop_allplay_runtime; then
            state_write error "重启前未能停止正在运行的 AllPlay"
            log_line "restart failed: old runtime did not stop"
            return 1
        fi
    fi
    if ! ensure_deployment; then
        state_write error "AllPlay 部署包校验或解包失败，请查看日志"
        return 1
    fi
    run_restart_media || rc=$?
    if runtime_ready; then
        if [ "$remember_user" = "1" ]; then
            mkdir -p "$DATA_DIR" 2>/dev/null || true
            : > "$USER_STARTED_MARKER"
        fi
        state_write running ""
        log_line "AllPlay is ready (restart_media rc=$rc)"
        return 0
    fi
    state_write error "AllPlay 启动脚本返回 $rc，但未检测到就绪服务"
    log_line "start failed: restart_media rc=$rc; ready file/service check failed"
    return 1
}

worker_stop() {
    local user_stop="${1:-0}"
    if [ "$user_stop" = "1" ] && [ ! -e "$PAUSED_MARKER" ]; then
        # A later explicit start removed the marker while this worker was
        # waiting for the lock. Latest user intent wins.
        log_line "user stop skipped: superseded by a newer start"
        return 0
    fi
    state_write stopping ""
    if ! stop_allplay_runtime; then
        state_write error "停止 AllPlay 超时，请查看服务状态"
        log_line "stop failed: AllPlay processes remain active"
        return 1
    fi
    state_write stopped ""
    if [ "$user_stop" = "0" ]; then
        rm -f "$STOP_PENDING" 2>/dev/null || true
    fi
    log_line "AllPlay stopped"
    return 0
}

wait_for_lifecycle_stop() {
    local i=0
    while [ -e "$STOP_PENDING" ]; do
        i=$((i + 1))
        if [ "$i" -ge 60 ]; then
            log_line "boot start deferred: a lifecycle stop is still pending"
            return 1
        fi
        sleep 1
    done
    return 0
}

restore_runit_links() {
    [ -d "$RUNIT_RSV" ] || return 0
    local link target base orig
    for link in "$RUNIT_RSV"/*; do
        [ -L "$link" ] || continue
        target="$(readlink "$link" 2>/dev/null || true)"
        case "$target" in
            "$RUNTIME_DIR/run-modes/"*) ;;
            *) continue ;;
        esac
        base="${target##*/}"
        orig="$RUNIT_MODES/$base"
        [ -d "$orig" ] || continue
        ln -sfn "$orig" "$link" || log_line "failed to restore runit link $link"
    done
}

unmount_overlay() {
    local target="$ROOT/usr/tesla/UI/apps" source=""
    [ -r "$PROC_MOUNTINFO" ] || return 0
    source="$(awk -v t="$target" '
        $5 == t {
            for (i = 7; i <= NF; i++) {
                if ($i == "-") { print $(i + 2); exit }
            }
        }' "$PROC_MOUNTINFO" 2>/dev/null || true)"
    [ -n "$source" ] || return 0
    case "$source" in
        "$DEPLOY_DIR/ui-apps") ;;
        *) return 0 ;;
    esac
    if command -v umount >/dev/null 2>&1; then
        umount "$target" >/dev/null 2>&1 || umount -l "$target" >/dev/null 2>&1 || return 1
    else
        return 1
    fi
    return 0
}

worker_cleanup() {
    state_write cleaning ""
    cleanup_log "cleanup requested"
    if ! stop_allplay_runtime; then
        state_write cleanup_failed "停止 AllPlay 失败，未执行破坏性清理"
        cleanup_log "FAILED: AllPlay runtime did not stop; no files were removed"
        return 1
    fi
    sv_cmd -w 10 down "$ALLPLAY_SERVICE" >/dev/null 2>&1 || true
    restore_runit_links
    if ! unmount_overlay; then
        state_write cleanup_failed "无法卸载 AllPlay 的 QtCar 覆盖挂载，未删除运行文件"
        cleanup_log "FAILED: could not unmount the AllPlay overlay"
        return 1
    fi
    rm -rf "$DEPLOY_DIR" "$RUNTIME_DIR" "$ROOT/run/service/allplay" "$ROOT/run/allplay" 2>/dev/null || true
    rm -f "$ROOT/run"/allplay-usb.log "$ROOT/run"/allplay-rootd.* 2>/dev/null || true
    rm -f "$ROOT/tmp/PROC_ICE_X_REBOOT.py" "$ROOT/tmp/PROC_ICE_X_REBOOT.py.orig" 2>/dev/null || true
    cleanup_log "SUCCESS: stopped AllPlay, restored runit links, removed runtime files"
    rm -rf "$DATA_DIR" 2>/dev/null || true
    rm -rf "$MANAGER_DIR" 2>/dev/null || true
    return 0
}

run_worker() {
    local op="${1:-}" rc=1
    WORKER_PID="$$"
    trap lock_release EXIT
    if ! require_root; then return 1; fi
    mkdir -p "$MANAGER_DIR" 2>/dev/null || true
    printf '%s\n' "$$" > "$WORKER_PID_FILE" 2>/dev/null || true
    if [ "$op" = "boot" ]; then
        # The old service's stop worker owns the same lock. Wait before taking
        # it so a new service never starts AllPlay ahead of an in-flight stop.
        wait_for_lifecycle_stop || return 1
    fi
    if ! lock_acquire 120; then
        log_line "worker $op could not acquire control lock"
        return 1
    fi
    case "$op" in
        start) worker_start 0 1; rc=$? ;;
        boot)
            if [ -e "$USER_STARTED_MARKER" ]; then
                worker_start 0 0
                rc=$?
            else
                state_write awaiting_user ""
                log_line "boot start skipped: waiting for the first explicit user start"
                rc=0
            fi
            ;;
        restart) worker_start 1 1; rc=$? ;;
        stop) worker_stop 0; rc=$? ;;
        stop-user) worker_stop 1; rc=$? ;;
        cleanup) worker_cleanup; rc=$? ;;
        *) log_line "unknown worker operation: $op"; rc=1 ;;
    esac
    lock_release
    return "$rc"
}

spawn_worker() {
    local op="$1" script="$MANAGER_DIR/allplayctl.sh" log="$WORKER_LOG" pid=""
    if ! require_root; then return 1; fi
    mkdir -p "$MANAGER_DIR" "$DATA_DIR" || return 1
    if [ "$SELF" != "$script" ]; then
        if ! cp -f "$SELF" "$script.tmp.$$" || ! chmod 700 "$script.tmp.$$" || \
           ! mv -f "$script.tmp.$$" "$script"; then
            rm -f "$script.tmp.$$" 2>/dev/null || true
            log_line "failed to copy allplayctl.sh to $MANAGER_DIR"
            return 1
        fi
    fi
    chmod 700 "$MANAGER_DIR" "$script" 2>/dev/null || true
    if command -v setsid >/dev/null 2>&1; then
        setsid /bin/bash "$script" __worker "$op" </dev/null >> "$log" 2>&1 &
        pid=$!
    else
        nohup /bin/bash "$script" __worker "$op" </dev/null >> "$log" 2>&1 &
        pid=$!
    fi
    [ -n "$pid" ] || return 1
    printf '%s\n' "$pid" > "$WORKER_PID_FILE"
    log_line "scheduled worker: $op pid=$pid"
    return 0
}

radio_values() {
    RADIO_BT="unknown"
    RADIO_HOTSPOT="unknown"
    RADIO_PENDING=""
    local version="" bt="" hotspot="" pending=""
    if [ -r "$ROOTD_STATE_FILE" ]; then
        IFS=' ' read -r version bt hotspot pending _ < "$ROOTD_STATE_FILE" || true
        case "$version" in v[1-5]) ;; *) return 0 ;; esac
        case "$bt" in 1) RADIO_BT="on" ;; 0) RADIO_BT="off" ;; esac
        case "$hotspot" in 1) RADIO_HOTSPOT="on" ;; 0) RADIO_HOTSPOT="off" ;; esac
        case "$pending" in
            ''|*[!0-9]*) ;;
            *)
                if [ $((pending & 1)) -ne 0 ]; then RADIO_BT="pending"; fi
                if [ $((pending & 2)) -ne 0 ]; then RADIO_HOTSPOT="pending"; fi
                ;;
        esac
    fi
}

cmd_status() {
    local active="false" sv_on="false" state="stopped" phase="" desired="awaiting_user"
        err="" worker="false" rootd=0 usb=0 rx=0 view=0 version="" user_started="false"
    runtime_ready && active="true"
    sv_running && sv_on="true"
    worker_alive && worker="true"
    phase="$(state_field phase '')"
    err="$(state_field last_error '')"
    if [ -e "$PAUSED_MARKER" ]; then
        desired="stopped"
    elif [ "$active" = "true" ] || [ -e "$USER_STARTED_MARKER" ]; then
        desired="running"
    fi
    [ -e "$USER_STARTED_MARKER" ] && user_started="true"
    if load_ready_pids; then
        rootd="${READY_PIDS[0]}"
        usb="${READY_PIDS[1]}"
        rx="${READY_PIDS[2]}"
        view="${READY_PIDS[3]}"
    fi
    if [ -e "$UNINSTALL_MARKER" ]; then
        state="cleanup_pending"
    elif [ "$active" = "true" ]; then
        state="running"
    elif [ "$phase" = "starting" ] && [ "$worker" = "true" ]; then
        state="starting"
    elif [ "$phase" = "stopping" ]; then
        state="stopping"
    elif [ "$phase" = "cleaning" ] || [ "$phase" = "cleanup_failed" ]; then
        state="cleanup_pending"
        [ "$phase" = "cleanup_failed" ] && state="error"
    elif [ "$phase" = "error" ]; then
        state="error"
    elif [ "$phase" = "awaiting_user" ]; then
        state="awaiting_user"
    elif [ "$phase" = "park_required" ]; then
        state="park_required"
    elif [ "$sv_on" = "true" ]; then
        state="degraded"
    elif [ "$phase" = "starting" ]; then
        state="error"
        [ -z "$err" ] && err="启动任务已退出，请查看运行日志"
    elif [ ! -e "$USER_STARTED_MARKER" ] && [ ! -e "$PAUSED_MARKER" ]; then
        state="awaiting_user"
    else
        state="stopped"
    fi
    radio_values
    if [ -r "$APP_DIR/tpkg.json" ]; then
        version="$(jq -r '.version // ""' "$APP_DIR/tpkg.json" 2>/dev/null || true)"
    fi
    jq -n --arg app "$APP_ID" --arg version "$version" --arg state "$state" \
        --arg phase "$phase" --arg desired "$desired" --arg err "$err" \
        --arg ts "$(now_iso)" --argjson active "$active" --argjson sv "$sv_on" \
        --argjson worker "$worker" --argjson rootd "$rootd" --argjson usb "$usb" \
        --argjson rx "$rx" --argjson view "$view" --arg bt "$RADIO_BT" \
        --arg hotspot "$RADIO_HOTSPOT" --arg pending "$RADIO_PENDING" \
        --argjson user_started "$user_started" \
        --arg deployed "$([ -f "$DEPLOY_DIR/.package-sha256" ] && echo true || echo false)" \
        '{
          ok:true, app_id:$app, version:$version, state:$state, phase:$phase,
          desired:$desired, active:$active, service_running:$sv, worker_alive:$worker,
          user_started:$user_started, deployed:($deployed == "true"), updated_at:$ts,
          pids:{rootd:$rootd, usb:$usb, receiver:$rx, view:$view},
          radio:{bluetooth:$bt, hotspot:$hotspot, pending:$pending},
          last_error:$err
        }'
}

cmd_logs() {
    local name="${1:-rootd}" file="" exists=false content=""
    case "$name" in
        rootd) file="$DEPLOY_DIR/rootd.log" ;;
        media) file="$DEPLOY_DIR/media.log" ;;
        restart) file="$DEPLOY_DIR/restart_media.log" ;;
        worker) file="$WORKER_LOG" ;;
        manager) file="$DATA_DIR/manager.log" ;;
        usb) file="$ROOT/run/allplay-usb.log" ;;
        cleanup) file="$CLEANUP_LOG" ;;
        *) json_error "未知日志名称: $name" "invalid_argument"; return 2 ;;
    esac
    if [ -f "$file" ]; then
        exists=true
        content="$(tail -n 80 "$file" 2>/dev/null | tail -c 16000 || true)"
    fi
    jq -n --arg name "$name" --arg content "$content" --argjson exists "$exists" \
        '{ok:true, name:$name, exists:$exists, content:$content}'
}

cmd_request() {
    local action="${1:-}" pid="" msg=""
    case "$action" in
        start)
            [ ! -e "$UNINSTALL_MARKER" ] || { json_error "卸载清理正在进行，不能启动 AllPlay" "uninstall_pending"; return 1; }
            if ! park_confirmed; then
                if ! runtime_ready; then
                    state_write park_required "$PARK_REASON" 2>/dev/null || true
                fi
                jq -n --arg reason "$PARK_REASON" \
                    '{ok:false, code:"park_required", message:("启动前必须确认车辆处于 P 挡且车速为 0：" + $reason + "。启动请求未发送。")}'
                return 1
            fi
            rm -f "$PAUSED_MARKER"
            spawn_worker start || { json_error "无法启动后台任务" "spawn_failed"; return 1; }
            msg="已发送启动请求，AllPlay 将在后台准备部署并启动"
            ;;
        boot)
            if [ -e "$UNINSTALL_MARKER" ]; then
                jq -n '{ok:true, accepted:false, code:"uninstall_pending", message:"AllPlay 正在清理"}'
                return 0
            fi
            if [ -e "$PAUSED_MARKER" ]; then
                jq -n '{ok:true, accepted:false, code:"user_stopped", message:"AllPlay 已被用户停止"}'
                return 0
            fi
            if runtime_ready; then
                jq -n '{ok:true, accepted:true, code:"already_running", message:"AllPlay 已在运行"}'
                return 0
            fi
            if [ ! -e "$USER_STARTED_MARKER" ]; then
                state_write awaiting_user "" 2>/dev/null || true
                jq -n '{ok:true, accepted:false, code:"awaiting_user_start", message:"首次安装不会自动启动 AllPlay；请在车辆 Ready + P 挡后打开应用并点击启动。"}'
                return 0
            fi
            if ! park_confirmed; then
                state_write park_required "$PARK_REASON" 2>/dev/null || true
                jq -n --arg reason "$PARK_REASON" \
                    '{ok:true, accepted:false, code:"park_required", message:("自动启动已跳过：" + $reason + "。请在 P 挡后手动点击启动。")}'
                return 0
            fi
            spawn_worker boot || { json_error "无法启动后台任务" "spawn_failed"; return 1; }
            msg="已发送开机启动请求"
            ;;
        restart)
            [ ! -e "$UNINSTALL_MARKER" ] || { json_error "卸载清理正在进行，不能重启 AllPlay" "uninstall_pending"; return 1; }
            if ! park_confirmed; then
                if ! runtime_ready; then
                    state_write park_required "$PARK_REASON" 2>/dev/null || true
                fi
                jq -n --arg reason "$PARK_REASON" \
                    '{ok:false, code:"park_required", message:("重启前必须确认车辆处于 P 挡且车速为 0：" + $reason + "。重启请求未发送。")}'
                return 1
            fi
            rm -f "$PAUSED_MARKER"
            spawn_worker restart || { json_error "无法启动后台任务" "spawn_failed"; return 1; }
            msg="已发送重启请求；重启期间 QtCar 界面会重新加载"
            ;;
        stop)
            mkdir -p "$DATA_DIR" || { json_error "无法写入应用数据目录" "io_error"; return 1; }
            : > "$PAUSED_MARKER"
            if ! spawn_worker stop-user; then
                rm -f "$PAUSED_MARKER" 2>/dev/null || true
                json_error "无法启动后台任务" "spawn_failed"
                return 1
            fi
            msg="已发送停止请求"
            ;;
        lifecycle-stop)
            mkdir -p "$MANAGER_DIR" || { json_error "无法创建控制目录" "io_error"; return 1; }
            if [ -e "$STOP_PENDING" ]; then
                jq -n '{ok:true, accepted:true, action:$action, message:"伴生服务停止请求已在处理中"}'
                return 0
            fi
            : > "$STOP_PENDING"
            if ! spawn_worker stop; then
                rm -f "$STOP_PENDING" 2>/dev/null || true
                json_error "无法启动后台任务" "spawn_failed"
                return 1
            fi
            msg="已发送伴生服务停止请求"
            ;;
        *)
            json_error "未知控制动作" "invalid_argument"
            return 2
            ;;
    esac
    jq -n --arg action "$action" --arg msg "$msg" \
        '{ok:true, accepted:true, action:$action, message:$msg}'
}

cmd_radio() {
    local name="${1:-}" value="${2:-}" rc=0 out=""
    case "$name" in bluetooth|hotspot) ;; *)
        json_error "只支持 bluetooth 或 hotspot" "invalid_argument"
        return 2
        ;;
    esac
    case "$value" in on|off) ;; *)
        json_error "开关值必须为 on 或 off" "invalid_argument"
        return 2
        ;;
    esac
    if [ ! -x "$DEPLOY_DIR/bin/allplay-rootd" ]; then
        json_error "AllPlay 尚未部署" "not_deployed"
        return 1
    fi
    if ! runtime_ready; then
        json_error "AllPlay 服务未运行，请先启动" "not_running"
        return 1
    fi
    if command -v timeout >/dev/null 2>&1; then
        out="$(timeout -k 2 6 "$DEPLOY_DIR/bin/allplay-rootd" --request "$name" "$value" 2>&1)" || rc=$?
    else
        out="$("$DEPLOY_DIR/bin/allplay-rootd" --request "$name" "$value" 2>&1)" || rc=$?
    fi
    if [ "$rc" -ne 0 ]; then
        jq -n --arg msg "allplay-rootd 请求失败: $out" --arg name "$name" --arg value "$value" \
            --argjson rc "$rc" '{ok:false, code:"request_failed", radio:$name, value:$value, exit_code:$rc, message:$msg}'
        return 1
    fi
    jq -n --arg name "$name" --arg value "$value" \
        '{ok:true, radio:$name, value:$value, message:("已请求 " + $name + "=" + $value)}'
}

cmd_uninstall() {
    require_root || return 1
    mkdir -p "$DATA_DIR" || { json_error "无法写入应用数据目录" "io_error"; return 1; }
    : > "$PAUSED_MARKER"
    : > "$UNINSTALL_MARKER"
    if ! spawn_worker cleanup; then
        rm -f "$UNINSTALL_MARKER" "$PAUSED_MARKER" 2>/dev/null || true
        json_error "无法调度卸载清理任务" "spawn_failed"
        return 1
    fi
    jq -n '{ok:true, accepted:true, message:"已调度 AllPlay 停止与运行文件清理"}'
}

usage() {
    cat >&2 <<'EOF'
usage: allplayctl.sh <status|request-start|request-boot|request-restart|request-stop|lifecycle-stop|logs [name]|radio <bluetooth|hotspot> <on|off>|uninstall|__worker <op>>
EOF
    return 2
}

case "${1:-}" in
    status) cmd_status ;;
    request-start) cmd_request start ;;
    request-boot) cmd_request boot ;;
    request-restart) cmd_request restart ;;
    request-stop) cmd_request stop ;;
    lifecycle-stop) cmd_request lifecycle-stop ;;
    request) cmd_request "${2:-}" ;;
    logs) cmd_logs "${2:-rootd}" ;;
    radio) cmd_radio "${2:-}" "${3:-}" ;;
    uninstall) cmd_uninstall ;;
    __worker) run_worker "${2:-}" ;;
    *) usage ;;
esac
