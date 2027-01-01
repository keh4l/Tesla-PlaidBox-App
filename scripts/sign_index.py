#!/usr/bin/env python3
"""Sign or verify a PlaidBox tesla-appstore-index/v2 index with ECDSA P-256.

The private key is read from --key-file or PLAIDBOX_INDEX_SIGNING_KEY (PEM
contents in the environment). It is never written to the repository. The
signature is the Base64 encoding of the DER ECDSA-SHA256 signature expected by
PlaidBox as index.json.sig.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_INDEX = ROOT / "source" / "index.json"
P256_MARKERS = ("prime256v1", "P-256", "secp256r1")


class SignError(Exception):
    pass


def openssl(args: list[str], *, data: bytes | None = None) -> bytes:
    try:
        result = subprocess.run(
            ["openssl", *args],
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
    except OSError as exc:
        raise SignError(f"openssl is unavailable: {exc}") from exc
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip()
        raise SignError(f"openssl {' '.join(args)} failed: {detail}")
    return result.stdout


def write_secret_temp(pem: str) -> Path:
    fd, name = tempfile.mkstemp(prefix="plaidbox-index-key-", suffix=".pem")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(pem)
            if not pem.endswith("\n"):
                fh.write("\n")
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        Path(name).unlink(missing_ok=True)
        raise
    return Path(name)


def resolve_key(key_file: Path | None) -> tuple[Path, Path | None]:
    """Return (key_path, temporary_path_to_delete)."""
    if key_file is None:
        env_file = os.environ.get("PLAIDBOX_INDEX_SIGNING_KEY_FILE", "").strip()
        if env_file:
            key_file = Path(env_file).expanduser()
        elif os.environ.get("PLAIDBOX_INDEX_SIGNING_KEY"):
            temp = write_secret_temp(os.environ["PLAIDBOX_INDEX_SIGNING_KEY"])
            return temp, temp
    if key_file is None:
        raise SignError(
            "private key is required: pass --key-file or set PLAIDBOX_INDEX_SIGNING_KEY_FILE / "
            "PLAIDBOX_INDEX_SIGNING_KEY"
        )
    key_file = key_file.expanduser()
    if not key_file.is_file():
        raise SignError(f"private key file not found: {key_file}")
    if os.name == "posix" and (key_file.stat().st_mode & 0o077):
        raise SignError(f"private key permissions are too open (use chmod 600): {key_file}")
    return key_file, None


def public_material(key_path: Path) -> tuple[str, str]:
    text_args = ["pkey", "-in", str(key_path)]
    if os.environ.get("PLAIDBOX_INDEX_SIGNING_KEY_PASSPHRASE"):
        text_args += ["-passin", "env:PLAIDBOX_INDEX_SIGNING_KEY_PASSPHRASE"]
    text_args += ["-text", "-noout"]
    text = openssl(text_args).decode("utf-8", "replace")
    if "256 bit" not in text or not any(marker in text for marker in P256_MARKERS):
        raise SignError("private key is not an ECDSA P-256 (prime256v1) key")
    args = ["pkey", "-in", str(key_path)]
    if os.environ.get("PLAIDBOX_INDEX_SIGNING_KEY_PASSPHRASE"):
        args += ["-passin", "env:PLAIDBOX_INDEX_SIGNING_KEY_PASSPHRASE"]
    args += ["-pubout"]
    pem_bytes = openssl(args)
    pem = pem_bytes.decode("utf-8")
    if "BEGIN PUBLIC KEY" not in pem:
        raise SignError("openssl did not return a public key")
    with tempfile.NamedTemporaryFile(prefix="plaidbox-index-pub-", suffix=".pem", delete=False) as fh:
        fh.write(pem_bytes)
        pub_path = Path(fh.name)
    try:
        der = openssl(["pkey", "-pubin", "-in", str(pub_path), "-outform", "DER"])
    finally:
        pub_path.unlink(missing_ok=True)
    fingerprint = hashlib.sha256(der).hexdigest()
    return pem, fingerprint


def load_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SignError(f"cannot read index {path}: {exc}") from exc
    if not isinstance(data, dict) or data.get("schema") != "tesla-appstore-index/v2":
        raise SignError(f"not a tesla-appstore-index/v2 index: {path}")
    if not isinstance(data.get("repo"), dict) or not isinstance(data.get("packages"), list):
        raise SignError(f"index is missing repo/packages: {path}")
    return data


def verify_with_openssl(pem_bytes: bytes, signature: bytes, payload: bytes) -> None:
    with tempfile.TemporaryDirectory(prefix="plaidbox-index-verify-") as td:
        td_path = Path(td)
        pub = td_path / "public.pem"
        sig = td_path / "signature.der"
        data = td_path / "index.json"
        pub.write_bytes(pem_bytes)
        sig.write_bytes(signature)
        data.write_bytes(payload)
        openssl(
            [
                "dgst", "-sha256", "-verify", str(pub), "-signature", str(sig), str(data)
            ]
        )


def verify_document(index_path: Path, signature_path: Path, *, require_signature: bool) -> dict:
    data = load_json(index_path)
    repo = data["repo"]
    pem = repo.get("pubkey_ecdsa_p256_pem")
    fingerprint = repo.get("pubkey_sha256")
    if not pem or not fingerprint:
        if require_signature:
            raise SignError("index is unsigned (repo.pubkey_ecdsa_p256_pem/pubkey_sha256 missing)")
        return {
            "ok": True,
            "signed": False,
            "index": str(index_path),
            "message": "index is unsigned; first-run installs default to L1 until manually raised",
        }
    if not isinstance(pem, str) or "BEGIN PUBLIC KEY" not in pem:
        raise SignError("repo.pubkey_ecdsa_p256_pem is not a public key PEM")
    pub_text = openssl(["pkey", "-pubin", "-noout", "-text"], data=pem.encode("utf-8")).decode(
        "utf-8", "replace"
    )
    if not any(marker in pub_text for marker in P256_MARKERS):
        raise SignError("source public key is not P-256")
    pem_bytes = pem.encode("utf-8")
    with tempfile.NamedTemporaryFile(prefix="plaidbox-index-pub-", suffix=".pem", delete=False) as fh:
        fh.write(pem_bytes)
        pub_path = Path(fh.name)
    try:
        der = openssl(["pkey", "-pubin", "-in", str(pub_path), "-outform", "DER"])
    finally:
        pub_path.unlink(missing_ok=True)
    actual_fp = hashlib.sha256(der).hexdigest()
    if not isinstance(fingerprint, str) or fingerprint.lower() != actual_fp:
        raise SignError(
            f"repo.pubkey_sha256 does not match public key: expected {actual_fp}, "
            f"index says {fingerprint!r}"
        )
    if not signature_path.is_file():
        raise SignError(f"signature file missing: {signature_path}")
    try:
        signature_text = signature_path.read_text(encoding="ascii")
        signature = base64.b64decode("".join(signature_text.split()), validate=True)
    except (OSError, UnicodeError, ValueError) as exc:
        raise SignError(f"signature is not valid Base64: {signature_path}: {exc}") from exc
    if not signature:
        raise SignError(f"signature file is empty: {signature_path}")
    verify_with_openssl(pem_bytes, signature, index_path.read_bytes())
    return {
        "ok": True,
        "signed": True,
        "index": str(index_path),
        "signature": str(signature_path),
        "pubkey_sha256": actual_fp,
    }


def sign_document(index_path: Path, signature_path: Path, key_path: Path) -> dict:
    pem, fingerprint = public_material(key_path)
    data = load_json(index_path)
    data["repo"]["pubkey_ecdsa_p256_pem"] = pem
    data["repo"]["pubkey_sha256"] = fingerprint
    payload = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    args = ["dgst", "-sha256", "-sign", str(key_path)]
    if os.environ.get("PLAIDBOX_INDEX_SIGNING_KEY_PASSPHRASE"):
        args += ["-passin", "env:PLAIDBOX_INDEX_SIGNING_KEY_PASSPHRASE"]
    signature = openssl(args, data=payload)
    encoded = (base64.b64encode(signature).decode("ascii") + "\n").encode("ascii")
    verify_with_openssl(pem.encode("utf-8"), signature, payload)
    tmp_index = index_path.with_name(f".{index_path.name}.tmp.{os.getpid()}")
    tmp_signature = signature_path.with_name(f".{signature_path.name}.tmp.{os.getpid()}")
    try:
        tmp_index.write_bytes(payload)
        tmp_signature.write_bytes(encoded)
        os.chmod(tmp_index, 0o644)
        os.chmod(tmp_signature, 0o644)
        os.replace(tmp_index, index_path)
        os.replace(tmp_signature, signature_path)
    finally:
        tmp_index.unlink(missing_ok=True)
        tmp_signature.unlink(missing_ok=True)
    verify = verify_document(index_path, signature_path, require_signature=True)
    verify["message"] = "index signed and verified; publish index.json.sig beside index.json"
    verify["size_bytes"] = len(payload)
    verify["apps"] = [item.get("app_id") for item in data.get("packages", [])]
    return verify


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("sign", "verify"))
    parser.add_argument("--index", type=Path, default=DEFAULT_INDEX)
    parser.add_argument("--signature", type=Path, default=None)
    parser.add_argument("--key-file", type=Path, default=None)
    parser.add_argument("--require-signature", action="store_true")
    args = parser.parse_args(argv)
    index_path = args.index.resolve()
    signature_path = (args.signature or index_path.with_name(index_path.name + ".sig")).resolve()
    temp_key: Path | None = None
    try:
        if args.action == "sign":
            key_path, temp_key = resolve_key(args.key_file)
            try:
                result = sign_document(index_path, signature_path, key_path)
            finally:
                if temp_key is not None:
                    temp_key.unlink(missing_ok=True)
        else:
            result = verify_document(index_path, signature_path, require_signature=args.require_signature)
    except SignError as exc:
        print(f"sign-index failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
