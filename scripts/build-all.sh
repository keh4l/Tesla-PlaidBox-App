#!/bin/bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
bash "$ROOT/scripts/build-app.sh" allplay
bash "$ROOT/scripts/build-app.sh" szk-patches
bash "$ROOT/scripts/build-index.sh" "${1:-}"
