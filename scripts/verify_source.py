#!/usr/bin/env python3
"""Validate a committed PlaidBox source tree before GitHub Pages deployment."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
from sign_index import SignError, verify_document  # noqa: E402

PAGES_BASE = "https://keh4l.github.io/Tesla-PlaidBox-App"
PACKAGE_RE = re.compile(r"^(?P<app_id>[a-z][a-z-]*\.[a-z][a-z-]*)-(?P<version>[^/]+)\.tpkg\.tar\.gz$")
VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?$")


class VerifyError(Exception):
    pass


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def local_path_from_url(url: str, base_url: str, source_dir: Path) -> Path:
    prefix = base_url.rstrip("/") + "/"
    if not isinstance(url, str) or not url.startswith(prefix):
        raise VerifyError(f"URL is outside the Pages base: {url!r}")
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise VerifyError(f"URL is not HTTPS: {url}")
    rel = unquote(parsed.path[len(urlparse(prefix).path):])
    path = (source_dir / rel).resolve()
    if source_dir.resolve() not in path.parents:
        raise VerifyError(f"URL escapes source directory: {url}")
    return path


def verify(source_dir: Path, base_url: str, require_signature: bool) -> dict:
    source_dir = source_dir.resolve()
    base_url = base_url.rstrip("/")
    if not base_url.startswith("https://"):
        raise VerifyError("GitHub Pages base URL must use HTTPS")
    index_path = source_dir / "index.json"
    try:
        index = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise VerifyError(f"cannot read {index_path}: {exc}") from exc
    if index.get("schema") != "tesla-appstore-index/v2":
        raise VerifyError("index.json is not tesla-appstore-index/v2")
    repo = index.get("repo")
    packages = index.get("packages")
    if not isinstance(repo, dict) or not isinstance(packages, list) or not packages:
        raise VerifyError("index.json must contain repo and at least one package")
    if repo.get("homepage") != base_url:
        raise VerifyError(f"repo.homepage must be {base_url!r}, got {repo.get('homepage')!r}")
    seen: set[tuple[str, str]] = set()
    details = []
    for entry in packages:
        app_id = str(entry.get("app_id", ""))
        version = str(entry.get("version", ""))
        if not VERSION_RE.fullmatch(version):
            raise VerifyError(f"{app_id}: invalid version {version!r}")
        identity = (app_id, version)
        if identity in seen:
            raise VerifyError(f"duplicate package version: {app_id} {version}")
        seen.add(identity)
        if not re.fullmatch(r"[a-z][a-z-]*\.[a-z][a-z-]*", app_id):
            raise VerifyError(f"invalid app_id: {app_id!r}")
        package_url = str(entry.get("package_url", ""))
        icon_url = str(entry.get("icon_url", ""))
        if not package_url.endswith(f"/pkgs/{app_id}-{version}.tpkg.tar.gz"):
            raise VerifyError(f"{app_id}: package_url filename/version mismatch")
        package_path = local_path_from_url(package_url, base_url, source_dir)
        if not package_path.is_file():
            raise VerifyError(f"{app_id}: package file missing for {package_url}")
        if package_path.name != f"{app_id}-{version}.tpkg.tar.gz":
            raise VerifyError(f"{app_id}: package filename mismatch")
        actual = sha256_file(package_path)
        if actual != entry.get("sha256"):
            raise VerifyError(f"{app_id}: package SHA-256 mismatch")
        if package_path.stat().st_size != entry.get("size_bytes"):
            raise VerifyError(f"{app_id}: package size mismatch")
        icon_path = local_path_from_url(icon_url, base_url, source_dir)
        if not icon_path.is_file() or icon_path.read_bytes()[:8] != b"\x89PNG\r\n\x1a\n":
            raise VerifyError(f"{app_id}: icon file missing or not PNG")
        details.append(
            {
                "app_id": app_id,
                "version": version,
                "sha256": actual,
                "size_bytes": package_path.stat().st_size,
                "package": str(package_path.relative_to(source_dir)),
                "icon": str(icon_path.relative_to(source_dir)),
            }
        )
    try:
        sig = verify_document(
            index_path, index_path.with_name("index.json.sig"), require_signature=require_signature
        )
    except SignError as exc:
        raise VerifyError(str(exc)) from exc
    return {
        "ok": True,
        "base_url": base_url,
        "packages": details,
        "signature": sig,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_dir", type=Path, nargs="?", default=ROOT / "source")
    parser.add_argument("--base-url", default=PAGES_BASE)
    parser.add_argument("--require-signature", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = verify(args.source_dir, args.base_url, args.require_signature)
    except VerifyError as exc:
        print(f"source verification failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
