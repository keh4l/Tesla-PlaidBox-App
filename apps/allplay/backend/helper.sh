#!/bin/bash
# PlaidBox L4 helper entrypoint for the AllPlay WebApp.
# Keep this file free of banners on stdout: the bridge returns stdout as JSON.
set -u

APP_ID="tesla-plaidbox.allplay"
APP_DIR="/opt/games/usr/appstore/webapps/$APP_ID"
if [ -n "${ALLPLAY_TEST_ROOT:-}" ] && [ -n "${PLAIDBOX_APP_DIR:-}" ]; then
    APP_DIR="$PLAIDBOX_APP_DIR"
fi
CTL="$APP_DIR/backend/allplayctl.sh"
ACTION=""
ARG2=""
ARG3=""
# PlaidBox's privileged bridge passes helper_args as ONE string (for example
# "logs rootd" or "radio bluetooth on"), while lifecycle/subswitch callers may
# pass separate positional arguments. Support both without eval.
if [ "$#" -gt 1 ]; then
    ACTION="${1:-}"
    ARG2="${2:-}"
    ARG3="${3:-}"
else
    IFS=' ' read -r ACTION ARG2 ARG3 <<< "${1:-}"
fi

error_json() {
    jq -n --arg msg "$1" --arg code "${2:-error}" '{ok:false, code:$code, message:$msg}'
}

if [ ! -f "$CTL" ]; then
    error_json "AllPlay 控制脚本缺失，请重新安装应用" "missing_controller"
    exit 1
fi

case "$ACTION" in
    status)
        /bin/bash "$CTL" status
        ;;
    start)
        /bin/bash "$CTL" request-start
        ;;
    restart)
        /bin/bash "$CTL" request-restart
        ;;
    stop)
        /bin/bash "$CTL" request-stop
        ;;
    logs)
        /bin/bash "$CTL" logs "${ARG2:-rootd}"
        ;;
    radio)
        /bin/bash "$CTL" radio "${ARG2:-}" "${ARG3:-}"
        ;;
    bluetooth-on)
        /bin/bash "$CTL" radio bluetooth on
        ;;
    bluetooth-off)
        /bin/bash "$CTL" radio bluetooth off
        ;;
    hotspot-on)
        /bin/bash "$CTL" radio hotspot on
        ;;
    hotspot-off)
        /bin/bash "$CTL" radio hotspot off
        ;;
    on-stop)
        # Lifecycle hook from PlaidBox stop_service_one(): stop AllPlay, but
        # do not record a user stop, so re-enabling the service starts again.
        /bin/bash "$CTL" lifecycle-stop
        ;;
    on-uninstall)
        # PlaidBox removes the package directory immediately after this hook.
        # allplayctl copies itself to /run and schedules the slow cleanup.
        /bin/bash "$CTL" uninstall
        ;;
    __service-boot)
        /bin/bash "$CTL" request-boot
        ;;
    __lifecycle-stop)
        /bin/bash "$CTL" lifecycle-stop
        ;;
    *)
        error_json "未知 helper 动作: $ACTION" "invalid_action"
        exit 2
        ;;
esac
