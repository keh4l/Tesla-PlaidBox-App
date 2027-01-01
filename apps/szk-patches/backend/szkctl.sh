#!/bin/bash
# SZK manager controller for head-unit local root execution.
#
# The app bundles the reference SZK engine and a Linux Python runtime. This
# script prepares the runtime in the manager's own data directory and runs
# szk_manager.py locally with SZ_LOCAL=1. No SSH or Tailscale transport exists.
set -u

APP_ID="tesla-plaidbox.szk-patches"
PATH="${PATH:+$PATH:}/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
SELF="$(cd "$(dirname "$0")" 2>/dev/null && pwd)/$(basename "$0")"
ROOT=""
if [ -n "${SZK_TEST_ROOT:-}" ]; then
    case "$SZK_TEST_ROOT" in
        /tmp/*|/private/tmp/*|/var/folders/*|/private/var/folders/*) ROOT="$SZK_TEST_ROOT" ;;
        *)
            printf '%s\n' '{"ok":false,"message":"SZK_TEST_ROOT must be below a temporary directory"}'
            exit 1
            ;;
    esac
fi
APP_DIR="/opt/games/usr/appstore/webapps/$APP_ID"
if [ -n "$ROOT" ] && [ -n "${PLAIDBOX_APP_DIR:-}" ]; then
    APP_DIR="$PLAIDBOX_APP_DIR"
fi
CATALOG="$APP_DIR/http/features.json"
# Manager data is separate from Chromium's /opt/games/var/WebApp.<id>.
DATA_DIR="$ROOT/opt/games/usr/appstore/var/$APP_ID"
# The car mounts /opt/games/usr noexec, so the bundled Python runtime (and its
# shared objects) cannot execute from DATA_DIR there.  On the car keep the
# runtime on the exec-capable /tmp tmpfs; test roots keep it under DATA_DIR.
if [ -n "$ROOT" ]; then
    RUNTIME_DIR="$DATA_DIR/runtime"
else
    RUNTIME_DIR="/tmp/tesla-plaidbox-szk-patches/runtime"
fi
ENGINE_DIR="$DATA_DIR/engine"
ENGINE_STAMP="$ENGINE_DIR/.source.sha256"
RUNTIME_LOCK="$DATA_DIR/runtime.lock"
RUNTIME_ERROR="$DATA_DIR/runtime.error"
ARCHIVE="$APP_DIR/payload/szk-python.tar.gz"
ARCHIVE_SHA_FILE="$APP_DIR/payload.sha256"
MANAGER_SRC="$APP_DIR/backend/szk_manager.py"
LOCAL_BACKEND_SRC="$APP_DIR/backend/local_backend.py"
RUNTIME_SRC="$APP_DIR/runtime/szk"
RUNTIME_LOCK_HELD=""

error_json() {
    jq -n --arg msg "$1" --arg code "${2:-error}" '{ok:false, code:$code, message:$msg}'
}

cleanup_runtime_lock() {
    if [ -n "$RUNTIME_LOCK_HELD" ]; then
        rm -rf "$RUNTIME_LOCK"
        RUNTIME_LOCK_HELD=""
    fi
}
trap cleanup_runtime_lock EXIT

# Legacy/no-bundled-Python fallback: preserve DATA_DIR when a job is active,
# otherwise let the caller remove it.  The normal path uses szk_manager.py
# __uninstall under the same queue lock as job creation.
uninstall_fallback() {
    local active=0 state="" pid="" tmp="$DATA_DIR/uninstall.json.tmp.$$" now
    now="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    # Feed files through stdin: the car's AppArmor profile for /usr/bin/jq
    # denies jq opening app files itself.
    if [ -r "$DATA_DIR/job.json" ] && jq -e . < "$DATA_DIR/job.json" >/dev/null 2>&1; then
        state="$(jq -r '.state // ""' < "$DATA_DIR/job.json" 2>/dev/null || true)"
        pid="$(jq -r '.worker_pid // empty' < "$DATA_DIR/job.json" 2>/dev/null || true)"
        case "$state" in
            queued|running)
                if [ -z "$pid" ] || kill -0 "$pid" 2>/dev/null; then
                    active=1
                fi
                ;;
        esac
    fi
    if [ "$active" -eq 1 ]; then
        mkdir -p "$DATA_DIR" 2>/dev/null || true
        jq -n --arg ts "$now" --arg dir "$DATA_DIR" \
            --argjson job "$(cat "$DATA_DIR/job.json" 2>/dev/null)" \
            '{version:1,state:"active_job_preserved",requested_at:$ts,data_dir:$dir,
              job_id:($job.id // null),active_job:$job,patches_untouched:true,
              message:"检测到活动 SZK job；保留 DATA_DIR 并写入持久卸载标记；worker 到安全边界后退出，禁止新 job。"}' \
            > "$tmp" 2>/dev/null && mv -f "$tmp" "$DATA_DIR/uninstall.json" 2>/dev/null || rm -f "$tmp" 2>/dev/null || true
        jq -n '{ok:true,code:"uninstall_pending",uninstall_state:"active_job_preserved",
                remove_data_dir:false,data_preserved:true,patches_untouched:true,
                message:"检测到活动 SZK job；保留 DATA_DIR 并写入持久卸载标记；worker 到安全边界后退出，禁止新 job。"}'
        return 0
    fi
    case "$DATA_DIR" in
        */appstore/var/"$APP_ID")
            rm -rf "$DATA_DIR"
            ;;
        *)
            error_json "拒绝清理意外的数据路径" "unsafe_data_path"
            return 1
            ;;
    esac
    jq -n --arg ts "$now" '{ok:true,code:"uninstall_idle_cleaned",uninstall_state:"idle_cleaned",
            remove_data_dir:true,removed_runtime_state:true,patches_untouched:true,
            message:"无活动 SZK job；管理器数据与解包运行时已清理；车机补丁和 SZK 状态文件未改动。卸载前请先逐项回滚。"}'
    return 0
}

engine_source_stamp() {
    cat "$MANAGER_SRC" "$LOCAL_BACKEND_SRC" \
        "$APP_DIR"/runtime/szk/*.py "$APP_DIR/runtime/szk/catalog.tsv" "$CATALOG" \
        2>/dev/null | sha256sum | awk '{print $1}'
}

prepare_engine_copy() {
    local stamp tmp
    [ -f "$MANAGER_SRC" ] && [ -f "$LOCAL_BACKEND_SRC" ] && [ -f "$CATALOG" ] || return 1
    stamp="$(engine_source_stamp)" || return 1
    [ -n "$stamp" ] || return 1
    if [ -f "$ENGINE_DIR/szk_manager.py" ] && [ -f "$ENGINE_DIR/local_backend.py" ] \
       && [ -f "$ENGINE_DIR/features.json" ] && [ -r "$ENGINE_STAMP" ] \
       && [ "$(tr -d '[:space:]' < "$ENGINE_STAMP" 2>/dev/null)" = "$stamp" ]; then
        return 0
    fi
    mkdir -p "$DATA_DIR" 2>/dev/null || return 1
    tmp="$DATA_DIR/engine.tmp.$$"
    rm -rf "$tmp" 2>/dev/null || true
    mkdir -p "$tmp" 2>/dev/null || return 1
    if ! cp -f "$MANAGER_SRC" "$LOCAL_BACKEND_SRC" "$APP_DIR"/runtime/szk/*.py \
            "$APP_DIR/runtime/szk/catalog.tsv" "$tmp"/ 2>/dev/null; then
        rm -rf "$tmp"
        return 1
    fi
    if ! cp -f "$CATALOG" "$tmp/features.json" 2>/dev/null; then
        rm -rf "$tmp"
        return 1
    fi
    printf '%s\n' "$stamp" > "$tmp/.source.sha256" 2>/dev/null || { rm -rf "$tmp"; return 1; }
    rm -rf "$ENGINE_DIR" 2>/dev/null || true
    mv "$tmp" "$ENGINE_DIR" 2>/dev/null || { rm -rf "$tmp"; return 1; }
    return 0
}

case "${1:-}" in
    on-stop)
        jq -n '{ok:true, changed:false, message:"SZK 服务停止不自动回滚；补丁由逐项开关或手动恢复管理。"}'
        exit 0
        ;;
    on-uninstall)
        # Never touch /home/tesla/.trs_state.json or vehicle patch state here.
        export SZK_DATA_DIR="$DATA_DIR"
        uninstall_result=""
        if [ -x "$RUNTIME_DIR/python/bin/python3" ] && [ -f "$MANAGER_SRC" ]; then
            uninstall_result="$("$RUNTIME_DIR/python/bin/python3" "$MANAGER_SRC" __uninstall 2>/dev/null || true)"
        fi
        if [ -n "$uninstall_result" ] && printf '%s' "$uninstall_result" | jq -e '.uninstall_state == "active_job_preserved" or .uninstall_state == "idle_cleaned"' >/dev/null 2>&1; then
            printf '%s\n' "$uninstall_result"
            if printf '%s' "$uninstall_result" | jq -e '.remove_data_dir == true' >/dev/null 2>&1; then
                case "$DATA_DIR" in
                    */appstore/var/"$APP_ID") rm -rf "$DATA_DIR" ;;
                    *) error_json "拒绝清理意外的数据路径" "unsafe_data_path"; exit 1 ;;
                esac
            fi
            exit 0
        fi
        uninstall_fallback
        exit $?
        ;;
esac

if [ -n "$ROOT" ] && [ -n "${SZK_TEST_RUNNER:-}" ]; then
    # Test-only dispatch; unavailable outside an explicitly temporary root.
    exec "${SZK_TEST_PYTHON:-python3}" "$SZK_TEST_RUNNER" "$@"
fi

if [ -z "$ROOT" ] && [ "$(id -u)" -ne 0 ]; then
    error_json "SZK 管理器必须以车机 root 身份执行" "root_required"
    exit 1
fi

if [ ! -f "$CATALOG" ] || ! jq -e '.features | type == "array"' < "$CATALOG" >/dev/null 2>&1; then
    error_json "SZK 功能清单缺失或格式无效" "missing_catalog"
    exit 1
fi
if [ ! -f "$MANAGER_SRC" ] || [ ! -f "$LOCAL_BACKEND_SRC" ] || [ ! -d "$RUNTIME_SRC" ]; then
    error_json "SZK 管理器文件缺失；请重新安装应用" "runtime_files_missing"
    exit 1
fi
if [ ! -f "$ARCHIVE" ] || [ ! -r "$ARCHIVE_SHA_FILE" ]; then
    error_json "SZK 运行时载荷缺失；请重新安装应用" "runtime_payload_missing"
    exit 1
fi
expected_sha="$(tr -d '[:space:]' < "$ARCHIVE_SHA_FILE")"
case "$expected_sha" in
    [0-9a-f][0-9a-f]*) [ "${#expected_sha}" -eq 64 ] || expected_sha="" ;;
    *) expected_sha="" ;;
esac
if [ -z "$expected_sha" ]; then
    error_json "SZK 运行时哈希文件格式无效" "runtime_payload_hash_invalid"
    exit 1
fi
if [ ! -x "$(command -v tar 2>/dev/null || true)" ] || [ ! -x "$(command -v sha256sum 2>/dev/null || true)" ]; then
    error_json "缺少 tar 或 sha256sum，无法准备本地 Python 运行时" "runtime_tool_missing"
    exit 1
fi

python_bin="$RUNTIME_DIR/python/bin/python3"
stamp="$RUNTIME_DIR/.payload.sha256"
runtime_ready() {
    [ -x "$python_bin" ] && [ -r "$stamp" ] && [ "$(tr -d '[:space:]' < "$stamp" 2>/dev/null)" = "$expected_sha" ]
}

if ! runtime_ready; then
    if [ "${1:-}" != "__bootstrap" ]; then
        # Never hold the PlaidBox bridge call open during a 100+ MB unpack.
        if [ -s "$RUNTIME_ERROR" ]; then
            error_json "SZK 运行时准备失败：$(tr '\n' ' ' < "$RUNTIME_ERROR" | cut -c1-240)" "runtime_bootstrap_failed"
            exit 1
        fi
        if command -v setsid >/dev/null 2>&1; then
            setsid "$SELF" __bootstrap </dev/null >/dev/null 2>&1 &
        else
            nohup "$SELF" __bootstrap </dev/null >/dev/null 2>&1 &
        fi
        jq -n '{ok:false, code:"runtime_preparing", retry:true,
                message:"正在首次准备 SZK 本地 Python 运行时，请稍后重试"}'
        exit 0
    fi

    mkdir -p "$DATA_DIR" || { error_json "无法创建 SZK 数据目录" "data_dir_failed"; exit 1; }
    if mkdir "$RUNTIME_LOCK" 2>/dev/null; then
        RUNTIME_LOCK_HELD=1
        printf '%s\n' "$$" > "$RUNTIME_LOCK/pid"
    else
        lock_pid="$(cat "$RUNTIME_LOCK/pid" 2>/dev/null || true)"
        if [ -n "$lock_pid" ] && ! kill -0 "$lock_pid" 2>/dev/null; then
            rm -rf "$RUNTIME_LOCK"
            if mkdir "$RUNTIME_LOCK" 2>/dev/null; then
                RUNTIME_LOCK_HELD=1
                printf '%s\n' "$$" > "$RUNTIME_LOCK/pid"
            else
                jq -n '{ok:true, preparing:true, message:"SZK 运行时准备已在进行"}'
                exit 0
            fi
        else
            jq -n '{ok:true, preparing:true, message:"SZK 运行时准备已在进行"}'
            exit 0
        fi
    fi

    if runtime_ready; then
        rm -f "$RUNTIME_ERROR"
        cleanup_runtime_lock
    else
        actual_sha="$(sha256sum "$ARCHIVE" 2>/dev/null | awk '{print $1}')"
        if [ "$actual_sha" != "$expected_sha" ]; then
            printf '%s\n' "载荷 SHA-256 不匹配" > "$RUNTIME_ERROR"
            error_json "SZK 运行时载荷 SHA-256 不匹配" "runtime_payload_hash_mismatch"
            exit 1
        fi
        runtime_parent="${RUNTIME_DIR%/*}"
        mkdir -p "$runtime_parent" 2>/dev/null || true
        tmp_dir="$(mktemp -d "$runtime_parent/runtime.tmp.XXXXXX" 2>/dev/null)" || {
            printf '%s\n' "无法创建临时目录" > "$RUNTIME_ERROR"
            error_json "无法创建运行时临时目录" "runtime_tmp_failed"; exit 1;
        }
        if ! tar -xzf "$ARCHIVE" -C "$tmp_dir" >/dev/null 2>&1; then
            rm -rf "$tmp_dir"
            printf '%s\n' "tar 解包失败" > "$RUNTIME_ERROR"
            error_json "SZK 运行时解包失败" "runtime_extract_failed"
            exit 1
        fi
        if [ ! -x "$tmp_dir/python/bin/python3" ]; then
            rm -rf "$tmp_dir"
            printf '%s\n' "解包后缺少 python3" > "$RUNTIME_ERROR"
            error_json "SZK 运行时解包后缺少 python3" "runtime_python_missing"
            exit 1
        fi
        printf '%s\n' "$expected_sha" > "$tmp_dir/.payload.sha256"
        rm -rf "$RUNTIME_DIR"
        if ! mv "$tmp_dir" "$RUNTIME_DIR"; then
            rm -rf "$tmp_dir"
            printf '%s\n' "无法安装运行时目录" > "$RUNTIME_ERROR"
            error_json "SZK 运行时安装失败" "runtime_install_failed"
            exit 1
        fi
        rm -f "$RUNTIME_ERROR"
        cleanup_runtime_lock
    fi
fi

if ! prepare_engine_copy; then
    error_json "SZK 本地引擎副本准备失败" "engine_copy_failed"
    exit 1
fi

if [ "${1:-}" = "__bootstrap" ]; then
    startup_json="$(SZK_DATA_DIR="$DATA_DIR" "$RUNTIME_DIR/python/bin/python3" "$ENGINE_DIR/szk_manager.py" __startup 2>/dev/null || true)"
    if [ -n "$startup_json" ] && printf '%s' "$startup_json" | jq -e '.ok == true' >/dev/null 2>&1; then
        jq -n --argjson startup "$startup_json" \
            '{ok:true, prepared:true, startup:$startup,
              message:"SZK 本地运行时与引擎副本已就绪；启动清理已检查"}'
        exit 0
    fi
    error_json "SZK 启动清理检查失败" "startup_cleanup_failed"
    exit 1
fi

if [ ! -x "$RUNTIME_DIR/python/bin/python3" ]; then
    error_json "SZK 本地 Python 运行时不可执行" "runtime_python_not_executable"
    exit 1
fi

export SZ_LOCAL=1
export SZK_CATALOG="$ENGINE_DIR/features.json"
export SZK_DATA_DIR="$DATA_DIR"
export SZK_RUNTIME_DIR="$ENGINE_DIR"
export SZK_ENGINE_DIR="$ENGINE_DIR"
export PYTHONDONTWRITEBYTECODE=1
export PYTHONNOUSERSITE=1
exec "$RUNTIME_DIR/python/bin/python3" "$ENGINE_DIR/szk_manager.py" "$@"
