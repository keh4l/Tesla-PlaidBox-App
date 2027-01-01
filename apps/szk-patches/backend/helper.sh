#!/bin/bash
# PlaidBox L4 helper entrypoint for the SZK manager.
# The file intentionally exposes lifecycle names required by stop_service_one().
set -u

APP_ID="tesla-plaidbox.szk-patches"
APP_DIR="/opt/games/usr/appstore/webapps/$APP_ID"
if [ -n "${SZK_TEST_ROOT:-}" ] && [ -n "${PLAIDBOX_APP_DIR:-}" ]; then
    APP_DIR="$PLAIDBOX_APP_DIR"
fi
CTL="$APP_DIR/backend/szkctl.sh"
ACTION=""
ARG2=""
# Bridge helper_args is a single string; subswitch callers use positional args.
if [ "$#" -gt 1 ]; then
    ACTION="${1:-}"
    ARG2="${2:-}"
else
    IFS=' ' read -r ACTION ARG2 <<< "${1:-}"
fi

error_json() {
    jq -n --arg msg "$1" --arg code "${2:-error}" '{ok:false, code:$code, message:$msg}'
}

if [ ! -f "$CTL" ]; then
    error_json "SZK 控制脚本缺失，请重新安装应用" "missing_controller"
    exit 1
fi

case "$ACTION" in
    status)
        /bin/bash "$CTL" status
        ;;
    apply|revert)
        /bin/bash "$CTL" "$ACTION" "${ARG2:-}"
        ;;
    subswitch-on|subswitch-off|subswitch-toggle)
        /bin/bash "$CTL" "$ACTION" "${ARG2:-}"
        ;;
    switch-status|switch-toggle)
        /bin/bash "$CTL" "$ACTION" "${ARG2:-}"
        ;;
    on-stop)
        # No patch runtime is managed by this skeleton version.
        /bin/bash "$CTL" on-stop
        ;;
    on-uninstall)
        # No feature can be enabled in this version, so there is nothing to
        # roll back on the vehicle. Only the manager's own data is removed.
        /bin/bash "$CTL" on-uninstall
        ;;
    *)
        error_json "未知 helper 动作: $ACTION" "invalid_action"
        exit 2
        ;;
esac
