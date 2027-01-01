#!/usr/bin/env python3
"""Generate a tesla-appstore-index/v2 source index from built .tpkg packages."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BASE_URL = "https://keh4l.github.io/Tesla-PlaidBox-App"
APP_ID_RE = re.compile(r"^[a-z][a-z-]*\.[a-z][a-z-]*$")
PACKAGE_RE = re.compile(r"^(?P<app_id>[a-z][a-z-]*\.[a-z][a-z-]*)-(?P<version>[^/]+)\.tpkg\.tar\.gz$")
VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:[-+](.*))?$")


class IndexError(Exception):
    pass


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def version_key(version: str):
    match = VERSION_RE.fullmatch(version)
    if not match:
        raise IndexError(f"invalid package version: {version}")
    major, minor, patch, pre = match.groups()
    # Stable releases sort after prereleases. Numeric prerelease pieces sort
    # numerically, which is sufficient for these local packages.
    pre_key = tuple(
        (0, int(part)) if part.isdigit() else (1, part)
        for part in (pre or "").split(".")
        if part
    )
    return (int(major), int(minor), int(patch), 0 if pre else 1, pre_key)


def read_tpkg(path: Path) -> tuple[str, dict]:
    try:
        with tarfile.open(path, "r:gz") as tf:
            members = tf.getmembers()
            tops = {m.name.split("/", 1)[0] for m in members if m.name.strip("/")}
            if len(tops) != 1:
                raise IndexError(f"{path.name}: expected exactly one top-level directory")
            top = next(iter(tops))
            meta = tf.extractfile(f"{top}/tpkg.json")
            if meta is None:
                raise IndexError(f"{path.name}: missing {top}/tpkg.json")
            payload = json.load(meta)
    except (tarfile.TarError, OSError, json.JSONDecodeError) as exc:
        raise IndexError(f"cannot read package {path.name}: {exc}") from exc
    if not isinstance(payload, dict):
        raise IndexError(f"{path.name}: tpkg.json must be an object")
    if payload.get("app_id") != top:
        raise IndexError(f"{path.name}: top-level directory and tpkg.json app_id differ")
    if not APP_ID_RE.fullmatch(str(payload.get("app_id", ""))):
        raise IndexError(f"{path.name}: invalid app_id")
    return top, payload


def require(payload: dict, key: str):
    if key not in payload or payload[key] in (None, ""):
        raise IndexError(f"{payload.get('app_id')}: tpkg.json is missing {key}")
    return payload[key]


def build_entry(package: Path, metadata: dict, sha: str, size: int, base_url: str) -> dict:
    app_id = metadata["app_id"]
    encoded_name = quote(package.name)
    entry = {
        "app_id": app_id,
        "name": require(metadata, "name"),
        "summary": require(metadata, "summary"),
        "version": require(metadata, "version"),
        "type": metadata.get("type", "webapp"),
        "surfaces": metadata.get("surfaces", ["dock"]),
        "switch_meta": metadata.get("switch_meta", {}),
        "category": metadata.get("category", "tools"),
        "glyph": metadata.get("glyph", "AP"),
        "color": metadata.get("color", "linear-gradient(135deg,#0f766e,#0284c7)"),
        "icon_url": f"{base_url}/icons/{quote(app_id)}.png",
        "package_url": f"{base_url}/pkgs/{encoded_name}",
        "sha256": sha,
        "size_bytes": size,
        "permission_level": require(metadata, "permission_level"),
        "permissions": metadata.get("permissions", []),
        "runtime": metadata.get("runtime", {"allow_in_drive": False}),
        "compatibility": require(metadata, "compatibility"),
        "changelog": metadata.get("changelog", ""),
    }
    for key in ("launcher_title_ascii", "min_store_version", "min_os_arch", "max_glibc"):
        if metadata.get(key):
            entry[key] = metadata[key]
    return entry


def build(packages_dir: Path, icons_dir: Path, base_url: str, output: Path, repo_name: str) -> dict:
    base_url = base_url.rstrip("/")
    if not re.match(r"^(https?|file)://", base_url):
        raise IndexError("base URL must start with http://, https:// or file://")
    packages = sorted(packages_dir.glob("*.tpkg.tar.gz"))
    if not packages:
        raise IndexError(f"no packages found in {packages_dir}")
    entries: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for package in packages:
        if not PACKAGE_RE.fullmatch(package.name):
            raise IndexError(f"unexpected package filename: {package.name}")
        app_id, metadata = read_tpkg(package)
        if package.name != f"{app_id}-{metadata.get('version')}.tpkg.tar.gz":
            raise IndexError(f"package filename does not match tpkg.json: {package.name}")
        identity = (app_id, str(metadata.get("version")))
        if identity in seen:
            raise IndexError(f"duplicate package version: {app_id} {identity[1]}")
        seen.add(identity)
        icon = icons_dir / f"{app_id}.png"
        if not icon.is_file():
            raise IndexError(f"missing source icon: {icon.name}")
        entries.append(build_entry(package, metadata, sha256_file(package), package.stat().st_size, base_url))
    entries.sort(key=lambda e: (e["app_id"], tuple(-n for n in version_key(e["version"])[:3]), e["version"]))
    index = {
        "schema": "tesla-appstore-index/v2",
        "repo": {
            "id": "tesla-plaidbox-app",
            "name": repo_name,
            "maintainer": "keh4l",
            "homepage": base_url,
            "updated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        },
        "packages": entries,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=output.parent, delete=False) as fh:
        json.dump(index, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
        tmp = Path(fh.name)
    tmp.replace(output)
    output.chmod(0o644)
    return index


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--packages-dir", type=Path, default=ROOT / "source" / "pkgs")
    parser.add_argument("--icons-dir", type=Path, default=ROOT / "source" / "icons")
    parser.add_argument("--output", type=Path, default=ROOT / "source" / "index.json")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--repo-name", default="Tesla PlaidBox Apps")
    args = parser.parse_args(argv)
    try:
        index = build(args.packages_dir, args.icons_dir, args.base_url, args.output, args.repo_name)
    except IndexError as exc:
        print(f"index build failed: {exc}", file=sys.stderr)
        return 1
    print(f"wrote {args.output} ({len(index['packages'])} packages, base {args.base_url})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
