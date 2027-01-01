#!/bin/bash
# Generate the offline P-256 key used to sign source/index.json.
# The private key destination must be outside this repository.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
KEY_PATH="${1:-$HOME/.config/tesla-plaidbox-app/index-signing-key.pem}"

case "$KEY_PATH" in
    /*) ;;
    *) KEY_PATH="$PWD/$KEY_PATH" ;;
esac
case "$KEY_PATH" in
    "$ROOT"/*|"$ROOT/")
        echo "refusing to create a private signing key inside the repository: $KEY_PATH" >&2
        exit 2
        ;;
esac
if [ -e "$KEY_PATH" ]; then
    echo "key already exists; leaving it untouched: $KEY_PATH" >&2
    exit 3
fi

mkdir -p "$(dirname "$KEY_PATH")"
chmod 700 "$(dirname "$KEY_PATH")" 2>/dev/null || true
(
    umask 077
    openssl ecparam -name prime256v1 -genkey -noout -out "$KEY_PATH"
)
chmod 600 "$KEY_PATH"
PUB_PATH="${KEY_PATH}.pub.pem"
openssl ec -in "$KEY_PATH" -pubout -out "$PUB_PATH" >/dev/null 2>&1
chmod 644 "$PUB_PATH"
if command -v sha256sum >/dev/null 2>&1; then
    FP="$(openssl pkey -pubin -in "$PUB_PATH" -outform DER 2>/dev/null | sha256sum | awk '{print $1}')"
else
    FP="$(openssl pkey -pubin -in "$PUB_PATH" -outform DER 2>/dev/null | shasum -a 256 | awk '{print $1}')"
fi
printf 'private_key=%s\npublic_key=%s\npubkey_sha256=%s\n' "$KEY_PATH" "$PUB_PATH" "$FP"
printf 'Keep the private key offline and backed up; it is not part of the repository.\n'
