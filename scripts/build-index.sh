#!/bin/bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BASE_URL="${1:-${PLAIDBOX_SOURCE_BASE_URL:-https://keh4l.github.io/Tesla-PlaidBox-App}}"
OUTPUT="${2:-$ROOT/source/index.json}"
exec /usr/bin/env python3 "$ROOT/scripts/build_index.py" \
    --packages-dir "$ROOT/source/pkgs" \
    --icons-dir "$ROOT/source/icons" \
    --output "$OUTPUT" \
    --base-url "$BASE_URL"
