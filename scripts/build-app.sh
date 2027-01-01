#!/bin/bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
APP_NAME="${1:-}"
if [ -z "$APP_NAME" ]; then
    echo "usage: $0 <allplay|szk-patches> [build_app.py options]" >&2
    exit 2
fi
shift
APP_DIR="$ROOT/apps/$APP_NAME"
if [ ! -d "$APP_DIR" ]; then
    echo "unknown app: $APP_NAME" >&2
    exit 2
fi
exec /usr/bin/env python3 "$ROOT/scripts/build_app.py" "$APP_DIR" "$@"
