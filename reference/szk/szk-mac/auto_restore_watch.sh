#!/bin/bash
# Auto-replay the SZK patch state after the car reboots and the USB installer
# has brought PlaidBox + AllPlay + Tailscale back.  Runs once per car boot.
set -u
DIR="/Users/keh4l/allplay-build/szk-mac"
LAST="/Users/keh4l/allplay-build/szk-auto-restore.lastboot"
LOG="/Users/keh4l/allplay-build/szk-auto-restore.log"
LOCK="/tmp/szk-auto-restore.lock"
CAR="root@100.118.39.82"
SSH=(/usr/bin/ssh -o BatchMode=yes -o ConnectTimeout=6 -o StrictHostKeyChecking=no \
     -o UserKnownHostsFile=/tmp/tesla_known_hosts "$CAR")

mkdir "$LOCK" 2>/dev/null || exit 0
trap 'rmdir "$LOCK" 2>/dev/null' EXIT

bid=$("${SSH[@]}" 'cat /proc/sys/kernel/random/boot_id 2>/dev/null' 2>/dev/null) || exit 0
[ -n "$bid" ] || exit 0
[ "$bid" = "$(cat "$LAST" 2>/dev/null)" ] && exit 0

ready=$("${SSH[@]}" 'if [ -s /run/allplay-tesla/ready ] && [ -s /home/tesla/.trs_state.json ]; then echo READY; fi' 2>/dev/null) || exit 0
[ "$ready" = "READY" ] || exit 0

echo "[$(date '+%F %T')] new car boot $bid; waiting 20s before restore" >> "$LOG"
sleep 20
cd "$DIR" || exit 0
out=$(/usr/bin/python3 restore.py --restore 2>>"$LOG")
rc=$?
printf '[%s] restore rc=%s\n%s\n' "$(date '+%F %T')" "$rc" "$out" >> "$LOG"
if [ $rc -eq 0 ] && printf '%s' "$out" | grep -q '"ok": true'; then
  # EAP apply restarts QtCar/qtcar-vehicle after the restore's post-restart
  # step, which can clear these camera switches again.  Re-assert them last.
  "${SSH[@]}" '/usr/local/bin/sdv FEATURE_CamViewerServiceEnabled true; /usr/local/bin/sdv GUI_CamViewerServiceEnabled true; /usr/local/bin/sdv GUI_mobileCameraAccessEnabled true' >> "$LOG" 2>&1
  echo "$bid" > "$LAST"
  echo "[$(date '+%F %T')] auto restore OK for $bid" >> "$LOG"
else
  echo "[$(date '+%F %T')] auto restore FAILED for $bid; will retry" >> "$LOG"
fi
