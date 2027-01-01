#!/bin/bash
# SZK manager skeleton backend.
#
# This version never invokes reference/szk, never writes vehicle data, never
# touches /home/tesla/.trs_state.json, and never restores patches at boot.
# It exposes the future action surface with an explicit runtime-disabled
# response until the ordering and safety work is revalidated on the vehicle.
set -u

PATH="${PATH:+$PATH:}/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
APP_ID="tesla-plaidbox.szk-patches"
ROOT=""
if [ -n "${SZK_TEST_ROOT:-}" ]; then
    case "$SZK_TEST_ROOT" in
        /tmp/*|/private/tmp/*|/var/folders/*|/private/var/folders/*) ;;
        *)
            printf '%s\n' '{"ok":false,"message":"SZK_TEST_ROOT must be below a temporary directory"}'
            exit 1
            ;;
    esac
    ROOT="$SZK_TEST_ROOT"
fi
APP_DIR="/opt/games/usr/appstore/webapps/$APP_ID"
if [ -n "$ROOT" ] && [ -n "${PLAIDBOX_APP_DIR:-}" ]; then
    APP_DIR="$PLAIDBOX_APP_DIR"
fi
CATALOG="$APP_DIR/http/features.json"
# Keep manager state separate from Chromium's /opt/games/var/WebApp.<id>.
DATA_DIR="$ROOT/opt/games/usr/appstore/var/$APP_ID"

now_iso() { date -u +%Y-%m-%dT%H:%M:%SZ; }

error_json() {
    jq -n --arg msg "$1" --arg code "${2:-error}" '{ok:false, code:$code, message:$msg}'
}

require_catalog() {
    if [ ! -r "$CATALOG" ] || ! jq -e '.features | type == "array"' "$CATALOG" >/dev/null 2>&1; then
        error_json "SZK 功能清单缺失或格式无效" "missing_catalog"
        return 1
    fi
}

feature_exists() {
    jq -e --arg id "$1" '.features | any(.id == $id)' "$CATALOG" >/dev/null 2>&1
}

cmd_status() {
    require_catalog || return 1
    jq --arg app "$APP_ID" --arg ts "$(now_iso)" '
        {
          ok:true,
          app_id:$app,
          runtime_enabled:false,
          auto_restore_enabled:false,
          post_apply_hold_enabled:false,
          vehicle_state_observed:false,
          state_source:"catalog_stub",
          updated_at:$ts,
          reason:(.reason // "运行时未接入"),
          feature_count:(.features | length),
          features:(
            .features | map(. + {
              enabled:false,
              runtime_state:"disabled",
              runtime_reason:"runtime_disabled",
              can_apply:false,
              can_revert:false
            })
          )
        }' "$CATALOG"
}

cmd_mutation() {
    local action="$1" feature="${2:-}"
    require_catalog || return 1
    if [ -z "$feature" ]; then
        jq -n --arg action "$action" \
            '{ok:false, code:"missing_feature_id", action:$action, message:"必须提供功能 ID"}'
        return 2
    fi
    if ! feature_exists "$feature"; then
        jq -n --arg action "$action" --arg feature "$feature" \
            '{ok:false, code:"unknown_feature", action:$action, feature_id:$feature,
              message:"功能清单中没有这个 ID"}'
        return 2
    fi
    jq -n --arg action "$action" --arg feature "$feature" '
        {
          ok:false,
          code:"runtime_disabled",
          action:$action,
          feature_id:$feature,
          applied:false,
          reverted:false,
          runtime_state:"disabled",
          message:"本地骨架版本未接入 SZK 运行时；未写入、未回滚，也未改动车机状态。"
        }'
}

cmd_uninstall() {
    # There is no manager runtime state to preserve in the skeleton. Remove
    # only this app's PlaidBox data directory; never touch the SZK state file.
    case "$DATA_DIR" in
        */appstore/var/"$APP_ID")
            rm -rf "$DATA_DIR" 2>/dev/null || true
            ;;
        *)
            error_json "拒绝清理意外的数据路径" "unsafe_data_path"
            return 1
            ;;
    esac
    jq -n '{ok:true, removed_runtime_state:false,
            message:"SZK 管理器骨架已卸载；此版本未应用补丁，未读取或修改车机 SZK 状态。"}'
}

case "${1:-}" in
    status) cmd_status ;;
    apply) cmd_mutation apply "${2:-}" ;;
    revert) cmd_mutation revert "${2:-}" ;;
    subswitch-on) cmd_mutation subswitch-on "${2:-}" ;;
    subswitch-off) cmd_mutation subswitch-off "${2:-}" ;;
    subswitch-toggle) cmd_mutation subswitch-toggle "${2:-}" ;;
    switch-status) cmd_mutation switch-status "${2:-}" ;;
    switch-toggle) cmd_mutation switch-toggle "${2:-}" ;;
    on-stop)
        jq -n '{ok:true, changed:false, message:"SZK 骨架没有运行中的补丁状态可停止。"}'
        ;;
    on-uninstall) cmd_uninstall ;;
    *)
        jq -n --arg action "${1:-}" \
            '{ok:false, code:"invalid_action", action:$action, message:"未知 SZK helper 动作"}'
        exit 2
        ;;
esac
