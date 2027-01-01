#!/usr/bin/env python3
"""Build a PlaidBox .tpkg.tar.gz from apps/<name>/.

The package format mirrors PlaidBox 2.9.9 install_extracted_pkg(): a single
top-level <app_id>/ directory, tpkg.json, and the normal WebApp/service files.
Payload files listed in payload-src.json are read-only reference artifacts and
are copied into the package only at build time.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP_ID_RE = re.compile(r"^[a-z][a-z-]*\.[a-z][a-z-]*$")
VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?$")
IGNORED_NAMES = {
    ".DS_Store",
    "__pycache__",
    "payload-src.json",
    "README.md",
}
IGNORED_SUFFIXES = {".pyc", ".pyo"}
REQUIRED_WEBAPP_FILES = (
    "tpkg.json",
    "webapp.json",
    "config",
    "icon.png",
    "store_icon.png",
    "http/index.html",
    "backend/helper.sh",
    "service/run",
    "service/stop",
)


class BuildError(Exception):
    pass


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_json(path: Path):
    try:
        with path.open("r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        raise BuildError(f"cannot read JSON {path}: {exc}") from exc


def ignored(rel: Path) -> bool:
    if any(part in IGNORED_NAMES for part in rel.parts):
        return True
    return rel.suffix in IGNORED_SUFFIXES


def validate_png(path: Path, *, exact: tuple[int, int] | None = None, max_size: int | None = None) -> None:
    data = path.read_bytes()
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n":
        raise BuildError(f"not a PNG file: {path}")
    if len(data) > 262144:
        raise BuildError(f"icon exceeds PlaidBox 256 KiB limit: {path}")
    width = int.from_bytes(data[16:20], "big")
    height = int.from_bytes(data[20:24], "big")
    if width <= 0 or height <= 0:
        raise BuildError(f"invalid PNG dimensions: {path}")
    if exact is not None and (width, height) != exact:
        raise BuildError(
            f"icon must be {exact[0]}x{exact[1]} to match the PlaidBox launcher: {path} is {width}x{height}"
        )
    if max_size is not None and (width > max_size or height > max_size):
        raise BuildError(f"icon exceeds {max_size}x{max_size} limit: {path} is {width}x{height}")


def copy_payloads(app_dir: Path, pkg_dir: Path) -> list[dict]:
    pkg_dir = pkg_dir.resolve()
    manifest_path = app_dir / "payload-src.json"
    if not manifest_path.exists():
        return []
    manifest = load_json(manifest_path)
    entries = manifest.get("payloads", []) if isinstance(manifest, dict) else []
    if not isinstance(entries, list):
        raise BuildError("payload-src.json: payloads must be an array")
    copied: list[dict] = []
    for item in entries:
        if not isinstance(item, dict):
            raise BuildError("payload-src.json: payload entry must be an object")
        src_rel = str(item.get("src", ""))
        dest_rel = str(item.get("dest", ""))
        expected = str(item.get("sha256", "")).lower()
        if not src_rel or not dest_rel or not re.fullmatch(r"[0-9a-f]{64}", expected):
            raise BuildError("payload-src.json: src, dest and sha256 are required")
        src = (ROOT / src_rel).resolve()
        if ROOT not in src.parents:
            raise BuildError(f"payload source must stay inside the repository: {src_rel}")
        if not src.is_file():
            raise BuildError(f"payload source missing: {src_rel}")
        dest = (pkg_dir / dest_rel).resolve()
        if pkg_dir not in dest.parents:
            raise BuildError(f"payload destination escapes package: {dest_rel}")
        actual = sha256_file(src)
        if actual != expected:
            raise BuildError(
                f"payload SHA-256 mismatch for {src_rel}: expected {expected}, got {actual}"
            )
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        dest.chmod(0o644)
        copied.append(
            {"src": src_rel, "dest": dest_rel, "sha256": actual, "size": dest.stat().st_size}
        )
    if len(copied) == 1:
        (pkg_dir / "payload.sha256").write_text(copied[0]["sha256"] + "\n", encoding="utf-8")
    return copied


def validate_app_tree(app_dir: Path) -> dict:
    tpkg_path = app_dir / "tpkg.json"
    if not tpkg_path.is_file():
        raise BuildError(f"missing {tpkg_path}")
    tpkg = load_json(tpkg_path)
    if not isinstance(tpkg, dict):
        raise BuildError("tpkg.json must contain an object")
    app_id = str(tpkg.get("app_id", ""))
    version = str(tpkg.get("version", ""))
    if not APP_ID_RE.fullmatch(app_id):
        raise BuildError(
            "tpkg.json app_id must be <vendor>.<app> using lowercase letters and hyphens"
        )
    if not VERSION_RE.fullmatch(version):
        raise BuildError("tpkg.json version must be a three-part version such as 1.0.0")
    if tpkg.get("type") != "webapp":
        raise BuildError("this builder currently packages webapp apps only")
    if tpkg.get("permission_level") != "L4":
        raise BuildError("the AllPlay/SZK packages require permission_level L4")
    surfaces = tpkg.get("surfaces")
    if not isinstance(surfaces, list) or not surfaces:
        raise BuildError("tpkg.json surfaces must be a non-empty array")
    compatibility = tpkg.get("compatibility")
    if not isinstance(compatibility, dict) or not compatibility.get("platforms"):
        raise BuildError("tpkg.json compatibility.platforms is required")
    for rel in REQUIRED_WEBAPP_FILES:
        if not (app_dir / rel).is_file():
            raise BuildError(f"missing required package file: {rel}")
    for name in ("webapp.json", "icon.png", "store_icon.png"):
        if not (app_dir / name).is_file():
            raise BuildError(f"missing required package file: {name}")
    validate_png(app_dir / "icon.png", exact=(160, 160))
    validate_png(app_dir / "store_icon.png", max_size=256)
    load_json(app_dir / "webapp.json")
    return tpkg


def collect_files(app_dir: Path) -> list[Path]:
    files: list[Path] = []
    for path in sorted(app_dir.rglob("*")):
        rel = path.relative_to(app_dir)
        if ignored(rel):
            continue
        if path.is_symlink():
            raise BuildError(f"symlinks are not supported in app packages: {rel}")
        if path.is_file():
            files.append(path)
    return files


def deterministic_tar(stage: Path, output: Path) -> None:
    epoch = int(os.environ.get("SOURCE_DATE_EPOCH", "0"))
    paths = [stage] + sorted(stage.rglob("*"), key=lambda p: p.relative_to(stage).as_posix())
    with output.open("wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0, compresslevel=9) as gz:
            with tarfile.open(fileobj=gz, mode="w", format=tarfile.GNU_FORMAT) as tf:
                for path in paths:
                    if path == stage:
                        arcname = os.path.basename(stage)
                    else:
                        arcname = f"{os.path.basename(stage)}/{path.relative_to(stage).as_posix()}"
                    rel = path.relative_to(stage).as_posix()
                    info = tarfile.TarInfo(arcname)
                    info.uid = 0
                    info.gid = 0
                    info.uname = ""
                    info.gname = ""
                    info.mtime = epoch
                    if path.is_dir():
                        info.type = tarfile.DIRTYPE
                        info.mode = 0o755
                        info.size = 0
                        tf.addfile(info)
                    elif path.is_file():
                        info.type = tarfile.REGTYPE
                        info.mode = 0o755 if os.access(path, os.X_OK) else 0o644
                        info.size = path.stat().st_size
                        with path.open("rb") as fh:
                            tf.addfile(info, fh)
                    else:
                        raise BuildError(f"unsupported file type in package: {rel}")


def build(app_dir: Path, out_dir: Path, source_dir: Path | None) -> dict:
    app_dir = app_dir.resolve()
    if not app_dir.is_dir():
        raise BuildError(f"app directory not found: {app_dir}")
    tpkg = validate_app_tree(app_dir)
    app_id = tpkg["app_id"]
    version = tpkg["version"]
    out_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{app_id}-{version}.tpkg.tar.gz"
    output = out_dir / filename
    copied_payloads: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="tpkg-stage-", dir=out_dir) as td:
        stage = Path(td) / app_id
        stage.mkdir(parents=True)
        for src in collect_files(app_dir):
            rel = src.relative_to(app_dir)
            dest = stage / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
            dest.chmod(0o755 if os.access(src, os.X_OK) else 0o644)
        copied_payloads = copy_payloads(app_dir, stage)
        if (app_dir / "payload.sha256").is_file() and not copied_payloads:
            shutil.copy2(app_dir / "payload.sha256", stage / "payload.sha256")
        for rel in REQUIRED_WEBAPP_FILES:
            if not (stage / rel).is_file():
                raise BuildError(f"staged package is missing {rel}")
        deterministic_tar(stage, output)
    digest = sha256_file(output)
    size = output.stat().st_size
    if source_dir is not None:
        pkgs = source_dir / "pkgs"
        icons = source_dir / "icons"
        pkgs.mkdir(parents=True, exist_ok=True)
        icons.mkdir(parents=True, exist_ok=True)
        shutil.copy2(output, pkgs / filename)
        shutil.copy2(app_dir / "store_icon.png", icons / f"{app_id}.png")
    return {
        "app_id": app_id,
        "version": version,
        "package": str(output),
        "sha256": digest,
        "size_bytes": size,
        "payloads": copied_payloads,
        "source_synced": source_dir is not None,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app_dir", type=Path)
    parser.add_argument("--out-dir", type=Path, default=ROOT / "dist")
    parser.add_argument("--source-dir", type=Path, default=ROOT / "source")
    parser.add_argument("--skip-source", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = build(
            args.app_dir,
            args.out_dir,
            None if args.skip_source else args.source_dir,
        )
    except BuildError as exc:
        print(f"build failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
