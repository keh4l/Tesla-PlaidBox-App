#!/usr/bin/env python3
"""Local contract and lifecycle tests for the PlaidBox app packages.

No vehicle, SSH, systemd/runit, or host vehicle path is touched. The AllPlay
lifecycle test uses a temporary root, a synthetic deploy archive, and fake
sv/umount commands. SZK helper dispatch uses a test runner; SZK orchestration is
tested with an in-memory fake backend, and only the harmless local-shell branch
of the packaged engine is exercised.
"""
from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import types
import unittest
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock
from urllib.parse import unquote, urlparse

ROOT = Path(__file__).resolve().parent.parent.parent
APP_IDS = ("tesla-plaidbox.allplay", "tesla-plaidbox.szk-patches")
ALLPLAY_PAYLOAD_SHA = "472d54916b67b1d65f9612c3183e8c27f39da3edde75a387314bff5e89be893f"
SZK_RUNTIME_SHA = "ef9f5f57239a37e2b2cb0d8b46224e0d42726a6cf052eb66031674138bc35388"
SZK_CORE_FILES = (
    "mcu_mod.py", "car_patch.py", "tesla_groups.py", "eap_mod.py",
    "sr_enhance.py", "lane_smooth_data.py", "trs_state.py", "restore.py",
    "catalog.tsv",
)
sys.path.insert(0, str(ROOT / "apps/szk-patches/backend"))
import local_backend  # noqa: E402
import szk_manager  # noqa: E402


def run(cmd, *args, **kwargs):
    return subprocess.run(cmd, *args, **kwargs)


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def write_exec(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def make_restricted_jq(bin_dir: Path) -> None:
    """Install a jq wrapper that mimics the car's AppArmor profile.

    On the car, /usr/bin/jq runs under an AppArmor profile that denies jq
    opening app files by path; jq still works when JSON arrives on stdin.
    This wrapper fails the same way when any argument names an existing file.
    """
    real = shutil.which("jq")
    if not real:
        raise AssertionError("jq is required to run the local test suite")
    write_exec(
        bin_dir / "jq",
        f"""#!/bin/sh
for arg in "$@"; do
    case "$arg" in
        -*) continue ;;
    esac
    if [ -f "$arg" ]; then
        printf 'jq: error: Could not open file %s: Permission denied\\n' "$arg" >&2
        exit 2
    fi
done
exec "{real}" "$@"
""",
    )


def add_tar_file(tf: tarfile.TarFile, name: str, data: bytes, mode: int = 0o755) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = mode
    info.mtime = 0
    tf.addfile(info, io.BytesIO(data))


def make_fake_payload(path: Path) -> None:
    fake_restart = r"""#!/bin/sh
set -eu
root="${ALLPLAY_TEST_ROOT:?}"
mkdir -p "$root/fake" "$root/run/allplay-tesla/sv/allplay"
printf 'start\n' >> "$root/fake/restart.log"
if [ -s "$root/fake/sv.pid" ] && kill -0 "$(cat "$root/fake/sv.pid")" 2>/dev/null; then
    exit 0
fi
sleep 600 &
pid=$!
printf '%s\n' "$pid" > "$root/fake/sv.pid"
printf '%s %s %s %s\n' "$pid" "$pid" "$pid" "$pid" > "$root/run/allplay-tesla/ready"
exit 0
"""
    fake_rootd = r"""#!/bin/sh
root="${ALLPLAY_TEST_ROOT:?}"
printf 'rootd-request: %s\n' "$*" >> "$root/fake/rootd-request.log"
if [ "${1:-}" = "--request" ] && [ "${2:-}" = "va-block" ] && [ "${3:-}" = "off" ] && [ -r "$root/run/allplay-rootd.state" ]; then
    printf 'v5 0 0 0 0 0 0 0 0 0\n' > "$root/run/allplay-rootd.state"
fi
exit 0
"""
    with tarfile.open(path, "w:gz") as tf:
        add_tar_file(tf, "allplay-tesla/restart_media.sh", fake_restart.encode())
        add_tar_file(tf, "allplay-tesla/bin/allplay-rootd", fake_rootd.encode())
        add_tar_file(tf, "allplay-tesla/inject/allplay_sched4.so", b"fake shared object", 0o644)


def make_fake_commands(bin_dir: Path) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    write_exec(
        bin_dir / "sv",
        r"""#!/bin/sh
set -u
if [ "${1:-}" = "-w" ]; then shift 2; fi
cmd="${1:-}"; svc="${2:-}"
pidfile="$ALLPLAY_TEST_ROOT/fake/sv.pid"
alive() {
    [ -s "$pidfile" ] || return 1
    kill -0 "$(cat "$pidfile")" 2>/dev/null
}
case "$cmd" in
    status)
        if alive; then
            echo "run: $svc: (pid $(cat "$pidfile")) 0s"
            exit 0
        fi
        echo "down: $svc: 0s"
        exit 1
        ;;
    stop|down|force-stop|force-shutdown)
        if alive; then
            pid="$(cat "$pidfile")"
            kill -TERM "$pid" 2>/dev/null || true
            i=0
            while kill -0 "$pid" 2>/dev/null; do
                i=$((i + 1))
                [ "$i" -ge 25 ] && { kill -KILL "$pid" 2>/dev/null || true; break; }
                sleep 0.1
            done
        fi
        rm -f "$pidfile" 2>/dev/null || true
        exit 0
        ;;
    *)
        exit 0
        ;;
esac
""",
    )
    write_exec(
        bin_dir / "umount",
        r"""#!/bin/sh
printf '%s\n' "$*" >> "${ALLPLAY_TEST_ROOT:?}/fake/umount.log"
exit 0
""",
    )
    write_exec(
        bin_dir / "lv",
        r"""#!/bin/sh
root="${ALLPLAY_TEST_ROOT:?}"
case "${1:-}" in
    VAPI_shiftState)
        [ -r "$root/fake/gear" ] && cat "$root/fake/gear" || echo P
        ;;
    VAPI_vehicleSpeed)
        [ -r "$root/fake/speed" ] && cat "$root/fake/speed" || echo 0.000
        ;;
    *)
        echo unknown
        exit 1
        ;;
esac
""",
    )


class PackageShapeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="plaidbox-local-test-")
        cls.base = Path(cls.tmp.name)
        cls.source = cls.base / "source"
        cls.dist = cls.base / "dist"
        cls.packages = {}
        for app in ("allplay", "szk-patches"):
            result = run(
                [
                    sys.executable,
                    str(ROOT / "scripts/build_app.py"),
                    str(ROOT / "apps" / app),
                    "--out-dir",
                    str(cls.dist),
                    "--source-dir",
                    str(cls.source),
                ],
                cwd=ROOT,
                text=True,
                capture_output=True,
            )
            if result.returncode != 0:
                raise AssertionError(result.stderr)
            info = json.loads(result.stdout)
            cls.packages[info["app_id"]] = info
        result = run(
            [
                sys.executable,
                str(ROOT / "scripts/build_index.py"),
                "--packages-dir",
                str(cls.source / "pkgs"),
                "--icons-dir",
                str(cls.source / "icons"),
                "--output",
                str(cls.base / "index.json"),
            ],
            cwd=ROOT,
            text=True,
            capture_output=True,
        )
        if result.returncode != 0:
            raise AssertionError(result.stderr)
        cls.index = json.loads((cls.base / "index.json").read_text(encoding="utf-8"))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_index_v2_contract(self):
        self.assertEqual(self.index["schema"], "tesla-appstore-index/v2")
        self.assertEqual(self.index["repo"]["id"], "tesla-plaidbox-app")
        entries = {item["app_id"]: item for item in self.index["packages"]}
        self.assertEqual(set(entries), set(APP_IDS))
        base = "https://keh4l.github.io/Tesla-PlaidBox-App"
        self.assertEqual(self.index["repo"]["homepage"], base)
        required = {
            "app_id", "name", "summary", "version", "type", "surfaces",
            "permission_level", "permissions", "compatibility", "package_url",
            "icon_url", "sha256", "size_bytes", "runtime", "changelog",
        }
        for app_id, entry in entries.items():
            self.assertTrue(required <= set(entry), app_id)
            self.assertEqual(entry["permission_level"], "L4")
            self.assertFalse(entry["compatibility"]["platforms"] == [])
            self.assertEqual(entry["compatibility"]["fw_min"], "2026.26.300")
            self.assertEqual(entry["compatibility"]["fw_max"], "2026.26.300.12")
            package_url = urlparse(entry["package_url"])
            self.assertEqual(package_url.scheme, "https")
            self.assertEqual(package_url.netloc, "keh4l.github.io")
            self.assertTrue(package_url.path.startswith("/Tesla-PlaidBox-App/pkgs/"))
            package = self.source / "pkgs" / Path(unquote(package_url.path)).name
            self.assertTrue(package.is_file(), package)
            self.assertEqual(entry["sha256"], digest(package))
            self.assertEqual(entry["size_bytes"], package.stat().st_size)
            icon_url = urlparse(entry["icon_url"])
            self.assertEqual(icon_url.scheme, "https")
            self.assertTrue(icon_url.path.startswith("/Tesla-PlaidBox-App/icons/"))
            icon = self.source / "icons" / Path(unquote(icon_url.path)).name
            self.assertTrue(icon.is_file(), icon)
            self.assertEqual(icon.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")

    def test_ecdsa_index_signing_and_pages_source_verification(self):
        with tempfile.TemporaryDirectory(prefix="plaidbox-sign-test-") as td:
            tmp = Path(td)
            publish = tmp / "source"
            shutil.copytree(self.source, publish)
            shutil.copy2(self.base / "index.json", publish / "index.json")
            key = tmp / "index-signing-key.pem"
            keygen = run(
                ["/bin/bash", str(ROOT / "scripts/generate-index-key.sh"), str(key)],
                cwd=ROOT, text=True, capture_output=True,
            )
            self.assertEqual(keygen.returncode, 0, keygen.stderr)
            self.assertTrue(key.is_file() and (key.stat().st_mode & 0o077) == 0)
            sign = run(
                [sys.executable, str(ROOT / "scripts/sign_index.py"), "sign",
                 "--index", str(publish / "index.json"), "--key-file", str(key)],
                cwd=ROOT, text=True, capture_output=True,
            )
            self.assertEqual(sign.returncode, 0, sign.stderr)
            signed = json.loads((publish / "index.json").read_text(encoding="utf-8"))
            self.assertIn("BEGIN PUBLIC KEY", signed["repo"]["pubkey_ecdsa_p256_pem"])
            self.assertRegex(signed["repo"]["pubkey_sha256"], r"^[0-9a-f]{64}$")
            self.assertTrue((publish / "index.json.sig").is_file())
            verify = run(
                [sys.executable, str(ROOT / "scripts/sign_index.py"), "verify",
                 "--index", str(publish / "index.json"), "--require-signature"],
                cwd=ROOT, text=True, capture_output=True,
            )
            self.assertEqual(verify.returncode, 0, verify.stderr)
            source_check = run(
                [sys.executable, str(ROOT / "scripts/verify_source.py"), str(publish),
                 "--base-url", "https://keh4l.github.io/Tesla-PlaidBox-App",
                 "--require-signature"],
                cwd=ROOT, text=True, capture_output=True,
            )
            self.assertEqual(source_check.returncode, 0, source_check.stderr)
            # Any byte change after signing must break verification.
            (publish / "index.json").write_bytes((publish / "index.json").read_bytes() + b" ")
            verify_bad = run(
                [sys.executable, str(ROOT / "scripts/sign_index.py"), "verify",
                 "--index", str(publish / "index.json"), "--require-signature"],
                cwd=ROOT, text=True, capture_output=True,
            )
            self.assertNotEqual(verify_bad.returncode, 0)

    def test_package_layout_and_payload(self):
        for app_id, expected in self.packages.items():
            package = Path(expected["package"])
            self.assertLess(package.stat().st_size, 67108864)
            with tarfile.open(package, "r:gz") as tf:
                members = tf.getmembers()
                tops = {m.name.split("/", 1)[0] for m in members if m.name}
                self.assertEqual(tops, {app_id})
                names = {m.name for m in members}
                for required in (
                    "tpkg.json", "webapp.json", "config", "icon.png",
                    "store_icon.png", "http/index.html", "backend/helper.sh",
                    "service/run", "service/stop",
                ):
                    self.assertIn(f"{app_id}/{required}", names)
                for member in members:
                    self.assertFalse(member.issym(), member.name)
                    self.assertFalse(member.islnk(), member.name)
                meta = json.load(tf.extractfile(f"{app_id}/tpkg.json"))
                self.assertEqual(meta["app_id"], app_id)
                self.assertEqual(meta["permission_level"], "L4")
                self.assertIs(meta["runtime"]["allow_in_drive"], True)
                webapp = json.load(tf.extractfile(f"{app_id}/webapp.json"))
                self.assertIs(webapp[app_id]["allowInDrive"], True)
                icon = tf.extractfile(f"{app_id}/icon.png").read()
                self.assertEqual(int.from_bytes(icon[16:20], "big"), 160)
                self.assertEqual(int.from_bytes(icon[20:24], "big"), 160)
                store_icon = tf.extractfile(f"{app_id}/store_icon.png").read()
                self.assertLessEqual(int.from_bytes(store_icon[16:20], "big"), 256)
                self.assertLessEqual(int.from_bytes(store_icon[20:24], "big"), 256)
                if app_id == "tesla-plaidbox.allplay":
                    self.assertEqual(meta["version"], "1.0.10")
                    payload = tf.extractfile(
                        f"{app_id}/payload/allplay-tesla-deploy.tar.gz"
                    ).read()
                    self.assertEqual(hashlib.sha256(payload).hexdigest(), ALLPLAY_PAYLOAD_SHA)
                    expected_hash = tf.extractfile(f"{app_id}/payload.sha256").read().decode().strip()
                    self.assertEqual(expected_hash, ALLPLAY_PAYLOAD_SHA)
                else:
                    self.assertEqual(meta["version"], "0.2.6")
                    for core in SZK_CORE_FILES:
                        self.assertIn(f"{app_id}/runtime/szk/{core}", names)
                    for required in (
                        "backend/szk_manager.py", "backend/local_backend.py",
                        "payload/szk-python.tar.gz", "payload.sha256",
                    ):
                        self.assertIn(f"{app_id}/{required}", names)
                    payload = tf.extractfile(
                        f"{app_id}/payload/szk-python.tar.gz"
                    ).read()
                    self.assertEqual(hashlib.sha256(payload).hexdigest(), SZK_RUNTIME_SHA)
                    expected_hash = tf.extractfile(f"{app_id}/payload.sha256").read().decode().strip()
                    self.assertEqual(expected_hash, SZK_RUNTIME_SHA)
                    self.assertFalse(any("reference/szk" in name for name in names))
                    for forbidden in ("sshkey.py", "auto_restore_watch.sh", "ssh_agent.sh"):
                        self.assertFalse(any(name.endswith("/" + forbidden) for name in names), forbidden)
                    mcu = tf.extractfile(f"{app_id}/runtime/szk/mcu_mod.py").read().decode()
                    self.assertNotIn("import sshkey", mcu)
                    self.assertNotIn("root@100.118.39.82", mcu)
                    restore = tf.extractfile(f"{app_id}/runtime/szk/restore.py").read().decode()
                    self.assertNotIn('run_step("EAP 最终保持"', restore)
                    self.assertNotIn("eap_mod.reassert_vapi()", restore)
                    self.assertIn("eap_mod.apply(do_autostart=False)", restore)
                    eap = tf.extractfile(f"{app_id}/runtime/szk/eap_mod.py").read().decode()
                    self.assertIn("def apply(do_autostart=False):", eap)

    def test_webapp_static_contract(self):
        for app in ("allplay", "szk-patches"):
            html = (ROOT / "apps" / app / "http/index.html").read_text(encoding="utf-8")
            HTMLParser().feed(html)
            ids = set(re.findall(r'\bid="([^"]+)"', html))
            js = (ROOT / "apps" / app / "http/app.js").read_text(encoding="utf-8")
            referenced = set(re.findall(r"\$\('([^']+)'\)", js))
            self.assertEqual(referenced - ids, set(), app)
            self.assertIn("TeslaAppStoreBridge", js)
            self.assertIn("appstore-bridge.js", html)
            if app == "allplay":
                self.assertIn('id="parkBanner"', html)
                self.assertIn("首次 L4 安装后 AllPlay 保持停止", html)
                self.assertIn("等待首次启动", js)
                self.assertIn("不再检查挡位和车速", html)
                self.assertNotIn("检查未通过时不会执行", html)
                self.assertNotIn("检查未通过时不会执行", js)
                self.assertNotIn("park_required", js)
            else:
                self.assertIn('id="restoreBtn"', html)
                self.assertIn('id="parkingGateState"', html)
                self.assertIn("LOCAL ROOT ENGINE", html)
                self.assertIn("runtime_state", js)
                self.assertIn("/usr/local/bin/lv", html)
                self.assertIn("不会阻止 apply、revert 或 restore", html)
                self.assertIn("卸载管理器", html)
                self.assertIn("卸载前必须", html)
                self.assertNotIn("强制检查 P 挡", js)
                self.assertNotIn("park_required", js)
                self.assertNotIn("runtime_disabled", js)
                self.assertNotIn("骨架", html)
        features = json.loads(
            (ROOT / "apps/szk-patches/http/features.json").read_text(encoding="utf-8")
        )
        self.assertEqual(features["schema"], "plaidbox-szk-feature-catalog/v1")
        self.assertEqual(features["catalog_version"], 2)
        self.assertTrue(features["runtime_enabled"])
        self.assertEqual(features["runtime_mode"], "local")
        self.assertFalse(features["auto_restore_enabled"])
        self.assertFalse(features["post_apply_hold_enabled"])
        self.assertTrue(features["manual_restore_requires_confirmation"])
        ids = [f["id"] for f in features["features"]]
        for required in (
            "vent", "otahide", "fsd", "drivemodes30012", "theater30012",
            "summon30012", "sr", "eap", "mcu", "webcam_full", "noflash",
            "live", "noelon",
        ):
            self.assertIn(required, ids)
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all(item["runtime_supported"] is True for item in features["features"]))
        self.assertTrue(all(item.get("runtime_binding") for item in features["features"]))
        for feature in features["features"]:
            if feature["id"] in {"eap", "mcu", "live", "webcam_full", "noflash"}:
                self.assertFalse(feature["manual_restore_safe"], feature["id"])
            else:
                self.assertTrue(feature["manual_restore_safe"], feature["id"])
        for feature in features["features"]:
            if feature["risk"] == "high":
                self.assertTrue(feature["requires_revalidation"], feature["id"])
            if feature["id"] in {"eap", "mcu", "live", "webcam_full", "noflash", "noelon"}:
                self.assertTrue(feature["requires_revalidation"], feature["id"])
            self.assertNotIn("noelon", feature.get("conflicts", []), feature["id"])
        noelon = next(item for item in features["features"] if item["id"] == "noelon")
        self.assertEqual(noelon["conflicts"], [])
        self.assertIn("hermes-livestream", noelon["summary"])
        for feature_id in ("mcu", "live", "webcam_full", "noflash"):
            feature = next(item for item in features["features"] if item["id"] == feature_id)
            self.assertEqual(feature["conflicts"], [], feature_id)


class SzkHelperTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="plaidbox-szk-helper-")
        self.root = Path(self.tmp.name)
        self.log = self.root / "fake-runner.log"
        self.runner = self.root / "fake_runner.py"
        self.runner.write_text(
            '''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
log = Path(os.environ["SZK_FAKE_LOG"])
with log.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(args) + "\\n")
action = args[0] if args else ""
if action == "status":
    print(json.dumps({"ok": True, "runtime_enabled": True,
                      "auto_restore_enabled": False, "post_apply_hold_enabled": False,
                      "vehicle_state_observed": True, "state_source": "vehicle_query",
                      "feature_count": 0, "features": []}))
elif action == "restore":
    print(json.dumps({"ok": True, "action": "restore", "args": args[1:]}))
else:
    print(json.dumps({"ok": True, "action": action, "args": args[1:],
                      "feature_id": args[1] if len(args) > 1 else ""}))
''',
            encoding="utf-8",
        )
        self.env = os.environ.copy()
        self.env["SZK_TEST_ROOT"] = str(self.root)
        self.env["PLAIDBOX_APP_DIR"] = str(ROOT / "apps/szk-patches")
        self.env["SZK_TEST_RUNNER"] = str(self.runner)
        self.env["SZK_TEST_PYTHON"] = sys.executable
        self.env["SZK_FAKE_LOG"] = str(self.log)

    def tearDown(self):
        self.tmp.cleanup()

    def helper(self, action: str, *args: str):
        result = run(
            ["/bin/bash", str(ROOT / "apps/szk-patches/backend/helper.sh"), action, *args],
            env=self.env,
            text=True,
            capture_output=True,
        )
        try:
            data = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise AssertionError(f"helper did not return JSON: {result.stdout!r} {result.stderr!r}") from exc
        return result, data

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def _fake_app_copy(self):
        app = self.root / "app-copy"
        shutil.copytree(ROOT / "apps/szk-patches/backend", app / "backend")
        shutil.copytree(ROOT / "apps/szk-patches/runtime/szk", app / "runtime/szk")
        (app / "http").mkdir(parents=True)
        shutil.copy2(
            ROOT / "apps/szk-patches/http/features.json",
            app / "http/features.json",
        )
        (app / "payload").mkdir(parents=True)
        # Runtime readiness is pre-seeded below, so the archive content is not
        # traversed by these tests; the hash file keeps szkctl's contract.
        (app / "payload/szk-python.tar.gz").write_bytes(b"test archive placeholder")
        (app / "payload.sha256").write_text(SZK_RUNTIME_SHA + "\n", encoding="utf-8")
        return app

    def _install_runtime_shim(self, data_dir: Path):
        python3 = data_dir / "runtime/python/bin/python3"
        python3.parent.mkdir(parents=True)
        python3.symlink_to(sys.executable)
        (data_dir / "runtime/.payload.sha256").write_text(SZK_RUNTIME_SHA + "\n", encoding="utf-8")

    def _uninstall_env(self, app: Path):
        env = self.env.copy()
        env.pop("SZK_TEST_RUNNER", None)
        env.pop("SZK_TEST_PYTHON", None)
        env["SZK_TEST_ROOT"] = str(self.root)
        env["PLAIDBOX_APP_DIR"] = str(app)
        return env

    def test_helper_dispatches_live_runtime_and_bridge_string_args(self):
        result, data = self.helper("status")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(data["ok"])
        self.assertTrue(data["runtime_enabled"])
        self.assertEqual(data["state_source"], "vehicle_query")
        result, data = self.helper("apply", "vent")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(data["args"], ["vent"])
        result = run(
            ["/bin/bash", str(ROOT / "apps/szk-patches/backend/helper.sh"), "subswitch-toggle eap"],
            env=self.env, text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["args"], ["eap"])
        result, data = self.helper("restore", "confirm")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(data["args"], ["confirm"])
        self.assertEqual(
            self.calls(),
            [["status"], ["apply", "vent"], ["subswitch-toggle", "eap"], ["restore", "confirm"]],
        )

    def test_on_stop_is_noop_and_on_uninstall_preserves_szk_sentinel(self):
        data_dir = self.root / "opt/games/usr/appstore/var/tesla-plaidbox.szk-patches"
        data_dir.mkdir(parents=True)
        (data_dir / "runtime").mkdir()
        sentinel = self.root / "home/tesla/.trs_state.json"
        sentinel.parent.mkdir(parents=True)
        sentinel.write_text('{"groups":["vent"]}\n', encoding="utf-8")
        before = sentinel.read_bytes()

        result, data = self.helper("on-stop")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(data["ok"])

        result, data = self.helper("on-uninstall")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(data["ok"])
        self.assertTrue(data["patches_untouched"])
        self.assertEqual(sentinel.read_bytes(), before)
        self.assertFalse(data_dir.exists())
        self.assertEqual(self.calls(), [])

    def test_on_uninstall_active_job_preserves_data_and_blocks_new_job(self):
        app = self._fake_app_copy()
        data_dir = self.root / "opt/games/usr/appstore/var/tesla-plaidbox.szk-patches"
        self._install_runtime_shim(data_dir)
        sentinel = self.root / "home/tesla/.trs_state.json"
        sentinel.parent.mkdir(parents=True)
        sentinel.write_text('{"groups":["vent"]}\n', encoding="utf-8")
        before = sentinel.read_bytes()
        job = {
            "id": "active-job", "state": "queued", "action": "apply", "arg": "vent",
            "feature_id": "vent", "requested_at": "2027-01-01T00:00:00Z",
            "worker_pid": os.getpid(),
        }
        (data_dir / "job.json").write_text(json.dumps(job) + "\n", encoding="utf-8")
        env = self._uninstall_env(app)
        started = time.monotonic()
        result = run(
            ["/bin/bash", str(app / "backend/helper.sh"), "on-uninstall"],
            env=env, text=True, capture_output=True,
        )
        elapsed = time.monotonic() - started
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertLess(elapsed, 8.0)
        self.assertEqual(data["uninstall_state"], "active_job_preserved")
        self.assertFalse(data["remove_data_dir"])
        self.assertTrue(data["data_preserved"])
        self.assertTrue(data["patches_untouched"])
        self.assertTrue(data_dir.is_dir())
        self.assertEqual(sentinel.read_bytes(), before)
        marker = json.loads((data_dir / "uninstall.json").read_text(encoding="utf-8"))
        self.assertEqual(marker["state"], "active_job_preserved")
        self.assertEqual(marker["job_id"], "active-job")

        with mock.patch.dict(os.environ, {
            "SZK_DATA_DIR": str(data_dir),
            "SZK_CATALOG": str(app / "http/features.json"),
        }):
            with mock.patch.object(szk_manager.subprocess, "Popen") as popen:
                denied, code = szk_manager._start_job("apply", "vent")
                self.assertEqual(code, 1)
                self.assertEqual(denied["code"], "uninstall_pending")
                self.assertEqual(denied["uninstall_state"], "blocked_by_uninstall")
                popen.assert_not_called()
            self.assertEqual(szk_manager._run_worker("active-job"), 1)
            job_after = json.loads((data_dir / "job.json").read_text(encoding="utf-8"))
            self.assertEqual(job_after["state"], "canceled_by_uninstall")
            self.assertTrue(job_after["uninstall_requested"])
            marker = json.loads((data_dir / "uninstall.json").read_text(encoding="utf-8"))
            self.assertEqual(marker["state"], "worker_exited")
            self.assertEqual(marker["worker_exit"]["job_id"], "active-job")
            self.assertEqual(marker["worker_exit"]["job_state"], "canceled_by_uninstall")
            denied_after, code = szk_manager._start_job("apply", "vent")
            self.assertEqual(code, 1)
            self.assertEqual(denied_after["code"], "uninstall_pending")
        self.assertTrue(data_dir.is_dir())
        self.assertEqual(sentinel.read_bytes(), before)

    def test_reinstall_startup_clears_worker_exited_marker_and_allows_apply(self):
        app = self._fake_app_copy()
        data_dir = self.root / "opt/games/usr/appstore/var/tesla-plaidbox.szk-patches"
        self._install_runtime_shim(data_dir)
        job = {
            "id": "active-job", "state": "queued", "action": "apply", "arg": "vent",
            "feature_id": "vent", "requested_at": "2027-01-01T00:00:00Z",
            "worker_pid": os.getpid(),
        }
        (data_dir / "job.json").write_text(json.dumps(job) + "\n", encoding="utf-8")
        env = self._uninstall_env(app)
        result = run(
            ["/bin/bash", str(app / "backend/helper.sh"), "on-uninstall"],
            env=env, text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["uninstall_state"], "active_job_preserved")
        with mock.patch.dict(os.environ, {
            "SZK_DATA_DIR": str(data_dir),
            "SZK_CATALOG": str(app / "http/features.json"),
        }):
            self.assertEqual(szk_manager._run_worker("active-job"), 1)
            self.assertEqual(
                json.loads((data_dir / "uninstall.json").read_text(encoding="utf-8"))["state"],
                "worker_exited",
            )
            # Simulate a new install directory, then startup/reinstall takes
            # the __bootstrap -> __startup cleanup path.
            shutil.rmtree(app)
            app = self._fake_app_copy()
            boot = run(
                ["/bin/bash", str(app / "backend/szkctl.sh"), "__bootstrap"],
                env=env, text=True, capture_output=True,
            )
            self.assertEqual(boot.returncode, 0, boot.stderr)
            boot_data = json.loads(boot.stdout)
            self.assertTrue(boot_data["prepared"])
            self.assertEqual(boot_data["startup"]["decision"], "cleared_worker_exited")
            self.assertTrue(boot_data["startup"]["cleaned"])
            self.assertFalse((data_dir / "uninstall.json").exists())
            self.assertFalse((data_dir / "job.json").exists())
            self.assertTrue((data_dir / "startup.json").is_file())

            class _Proc:
                pid = os.getpid()

            with mock.patch.object(szk_manager.subprocess, "Popen", return_value=_Proc()) as popen:
                accepted, code = szk_manager._start_job("apply", "vent")
                self.assertEqual(code, 0, accepted)
                self.assertTrue(accepted["accepted"])
                self.assertEqual(popen.call_count, 1)
                self.assertEqual(
                    json.loads((data_dir / "job.json").read_text(encoding="utf-8"))["state"],
                    "queued",
                )

    def test_on_uninstall_idle_job_cleans_data_dir_through_manager(self):
        app = self._fake_app_copy()
        data_dir = self.root / "opt/games/usr/appstore/var/tesla-plaidbox.szk-patches"
        self._install_runtime_shim(data_dir)
        sentinel = self.root / "home/tesla/.trs_state.json"
        sentinel.parent.mkdir(parents=True)
        sentinel.write_text('{"groups":["vent"]}\n', encoding="utf-8")
        before = sentinel.read_bytes()
        env = self._uninstall_env(app)
        started = time.monotonic()
        result = run(
            ["/bin/bash", str(app / "backend/helper.sh"), "on-uninstall"],
            env=env, text=True, capture_output=True,
        )
        elapsed = time.monotonic() - started
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertLess(elapsed, 8.0)
        self.assertEqual(data["uninstall_state"], "idle_cleaned")
        self.assertTrue(data["remove_data_dir"])
        self.assertFalse(data_dir.exists())
        self.assertEqual(sentinel.read_bytes(), before)

    def test_bootstrap_engine_copy_survives_app_directory_removal(self):
        app = self._fake_app_copy()
        data_dir = self.root / "opt/games/usr/appstore/var/tesla-plaidbox.szk-patches"
        self._install_runtime_shim(data_dir)
        env = self._uninstall_env(app)
        boot = run(
            ["/bin/bash", str(app / "backend/szkctl.sh"), "__bootstrap"],
            env=env, text=True, capture_output=True,
        )
        self.assertEqual(boot.returncode, 0, boot.stderr)
        self.assertTrue(json.loads(boot.stdout)["prepared"])
        engine = data_dir / "engine"
        for name in ("szk_manager.py", "local_backend.py", "features.json", "mcu_mod.py", "catalog.tsv"):
            self.assertTrue((engine / name).is_file(), name)
        shutil.rmtree(app)
        import_env = os.environ.copy()
        import_env.update({
            "SZ_LOCAL": "1",
            "SZK_RUNTIME_DIR": str(engine),
            "SZK_DATA_DIR": str(data_dir),
        })
        code = (
            "import sys; sys.path.insert(0, sys.argv[1]); "
            "import local_backend; local_backend.LocalBackend(); "
            "print('ENGINE_IMPORT_OK')"
        )
        imported = run(
            [sys.executable, "-c", code, str(engine)],
            env=import_env, text=True, capture_output=True,
        )
        self.assertEqual(imported.returncode, 0, imported.stderr)
        self.assertIn("ENGINE_IMPORT_OK", imported.stdout)

    def test_bootstrap_extracts_runtime_and_executes_bundled_python_stub(self):
        app = self.root / "fake-app"
        (app / "http").mkdir(parents=True)
        (app / "backend").mkdir(parents=True)
        (app / "runtime/szk").mkdir(parents=True)
        (app / "payload").mkdir(parents=True)
        (app / "http/features.json").write_text('{"features": []}\n', encoding="utf-8")
        manager = app / "backend/szk_manager.py"
        manager.write_text("# stub manager used only by this helper test\n", encoding="utf-8")
        manager.chmod(0o755)
        (app / "backend/local_backend.py").write_text("# stub local backend\n", encoding="utf-8")
        (app / "runtime/szk/mcu_mod.py").write_text("", encoding="utf-8")
        (app / "runtime/szk/catalog.tsv").write_text("stub\n", encoding="utf-8")
        dummy_python = b"#!/bin/sh\nprintf '%s' \"$*\" > \"$SZK_BOOT_LOG\"\nprintf '{\"ok\":true,\"runtime_enabled\":true,\"source\":\"dummy-runtime\"}\\n'\n"
        archive = app / "payload/szk-python.tar.gz"
        with tarfile.open(archive, "w:gz") as tf:
            info = tarfile.TarInfo("python/bin/python3")
            info.size = len(dummy_python)
            info.mode = 0o755
            tf.addfile(info, io.BytesIO(dummy_python))
        (app / "payload.sha256").write_text(digest(archive) + "\n", encoding="utf-8")
        env = self.env.copy()
        env.pop("SZK_TEST_RUNNER", None)
        env["SZK_TEST_ROOT"] = str(self.root)
        env["PLAIDBOX_APP_DIR"] = str(app)
        env["SZK_BOOT_LOG"] = str(self.root / "boot.log")
        szkctl = str(ROOT / "apps/szk-patches/backend/szkctl.sh")
        boot = run(["/bin/bash", szkctl, "__bootstrap"], env=env, text=True, capture_output=True)
        self.assertEqual(boot.returncode, 0, boot.stderr)
        self.assertTrue(json.loads(boot.stdout)["prepared"])
        runtime_python = self.root / "opt/games/usr/appstore/var/tesla-plaidbox.szk-patches/runtime/python/bin/python3"
        self.assertTrue(runtime_python.is_file() and os.access(runtime_python, os.X_OK))
        again = run(["/bin/bash", szkctl, "__bootstrap"], env=env, text=True, capture_output=True)
        self.assertEqual(again.returncode, 0, again.stderr)
        status = run(["/bin/bash", szkctl, "status"], env=env, text=True, capture_output=True)
        self.assertEqual(status.returncode, 0, status.stderr)
        data = json.loads(status.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["source"], "dummy-runtime")
        boot_args = (self.root / "boot.log").read_text(encoding="utf-8")
        self.assertTrue(boot_args.endswith("/engine/szk_manager.py status"), boot_args)
        engine = self.root / "opt/games/usr/appstore/var/tesla-plaidbox.szk-patches/engine"
        self.assertTrue((engine / "szk_manager.py").is_file())
        self.assertTrue((engine / "local_backend.py").is_file())
        self.assertTrue((engine / "features.json").is_file())
        self.assertTrue((engine / "mcu_mod.py").is_file())

    def test_helper_rejects_unknown_action_without_vehicle_access(self):
        result, data = self.helper("not-an-action")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(data["code"], "invalid_action")
        self.assertEqual(self.calls(), [])

    def test_catalog_check_and_bootstrap_work_with_restricted_jq(self):
        app = self.root / "fake-app"
        (app / "http").mkdir(parents=True)
        (app / "backend").mkdir(parents=True)
        (app / "runtime/szk").mkdir(parents=True)
        (app / "payload").mkdir(parents=True)
        (app / "http/features.json").write_text('{"features": []}\n', encoding="utf-8")
        manager = app / "backend/szk_manager.py"
        manager.write_text("# stub manager used only by this helper test\n", encoding="utf-8")
        manager.chmod(0o755)
        (app / "backend/local_backend.py").write_text("# stub local backend\n", encoding="utf-8")
        (app / "runtime/szk/mcu_mod.py").write_text("", encoding="utf-8")
        (app / "runtime/szk/catalog.tsv").write_text("stub\n", encoding="utf-8")
        dummy_python = (
            b"#!/bin/sh\n"
            b"printf '{\"ok\":true,\"runtime_enabled\":true,\"source\":\"dummy-runtime\"}\\n'\n"
        )
        archive = app / "payload/szk-python.tar.gz"
        with tarfile.open(archive, "w:gz") as tf:
            info = tarfile.TarInfo("python/bin/python3")
            info.size = len(dummy_python)
            info.mode = 0o755
            tf.addfile(info, io.BytesIO(dummy_python))
        (app / "payload.sha256").write_text(digest(archive) + "\n", encoding="utf-8")
        fakebin = self.root / "restricted-bin"
        make_restricted_jq(fakebin)
        env = self._uninstall_env(app)
        env["PATH"] = str(fakebin) + os.pathsep + env.get("PATH", "")
        szkctl = str(ROOT / "apps/szk-patches/backend/szkctl.sh")
        boot = run(["/bin/bash", szkctl, "__bootstrap"], env=env, text=True, capture_output=True)
        self.assertEqual(boot.returncode, 0, boot.stderr)
        boot_data = json.loads(boot.stdout)
        self.assertTrue(boot_data["ok"], boot_data)
        self.assertTrue(boot_data["prepared"], boot_data)
        status = run(["/bin/bash", szkctl, "status"], env=env, text=True, capture_output=True)
        self.assertEqual(status.returncode, 0, status.stderr)
        status_data = json.loads(status.stdout)
        self.assertTrue(status_data["ok"], status_data)
        self.assertEqual(status_data["source"], "dummy-runtime")

        # A catalog that really is invalid still reports missing_catalog.
        (app / "http/features.json").write_text('{"features": {}}\n', encoding="utf-8")
        bad = run(["/bin/bash", szkctl, "status"], env=env, text=True, capture_output=True)
        self.assertEqual(bad.returncode, 1)
        bad_data = json.loads(bad.stdout)
        self.assertEqual(bad_data["code"], "missing_catalog")

    def test_on_uninstall_fallback_reads_job_json_with_restricted_jq(self):
        app = self._fake_app_copy()
        data_dir = self.root / "opt/games/usr/appstore/var/tesla-plaidbox.szk-patches"
        data_dir.mkdir(parents=True)
        job = {
            "id": "active-job", "state": "running", "action": "apply", "arg": "vent",
            "feature_id": "vent", "requested_at": "2027-01-01T00:00:00Z",
            "worker_pid": os.getpid(),
        }
        (data_dir / "job.json").write_text(json.dumps(job) + "\n", encoding="utf-8")
        fakebin = self.root / "restricted-bin"
        make_restricted_jq(fakebin)
        env = self._uninstall_env(app)
        env["PATH"] = str(fakebin) + os.pathsep + env.get("PATH", "")
        result = run(
            ["/bin/bash", str(app / "backend/helper.sh"), "on-uninstall"],
            env=env, text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["uninstall_state"], "active_job_preserved")
        self.assertTrue(data_dir.is_dir())
        marker = json.loads((data_dir / "uninstall.json").read_text(encoding="utf-8"))
        self.assertEqual(marker["state"], "active_job_preserved")
        self.assertEqual(marker["job_id"], "active-job")
        self.assertEqual(marker["active_job"]["id"], "active-job")
        self.assertEqual(marker["active_job"]["worker_pid"], os.getpid())


class FakeSzkBackend:
    """In-memory stand-in for the packaged car runtime; never touches a car."""

    CAR_GROUPS = (
        "vent", "otahide", "fsd", "drivemodes30012",
        "theater30012", "summon30012", "noelon",
    )

    def __init__(self):
        self.calls = []
        self.data = {
            "runtime_available": True,
            "vehicle_state_observed": True,
            "build_profile": "amd30012",
            "build_supported": True,
            "car_patch": {
                "ok": True,
                "groups": {
                    gid: {"state": "off", "patches": 1, "total_patches": 1, "mounted": False}
                    for gid in self.CAR_GROUPS
                },
            },
            "mcu": {
                "ok": True,
                "flags": {
                    "bind_mounted": False, "flag_file": False, "gui_guarded": False,
                    "live_ready": False, "live_gated_off": False, "live_cam_dv": False,
                    "webcam_full_ready": False, "noflash_ready": False,
                },
                "raw": {"vapim": ""},
            },
            "eap": {
                "ok": True,
                "flags": {
                    "eap_dir": False, "eap_installed": False, "eap_running": False,
                    "eap_disabled": True, "eap_hook": False, "eap_enhanced": False,
                    "eap_summon": False, "eap_autopark": False, "eap_vapi_gaveup": False,
                },
            },
            "sr": {
                "ok": True,
                "flags": {
                    "md_lib": False, "md_zip": False, "lib_patched": False,
                    "zip_patched": False, "build_supported": True,
                },
                "raw": {},
            },
            "recorded": {},
            "eap_guard": False,
            "errors": [],
            "parking_gate": {
                "ok": True, "code": "ok", "reason_code": "ok",
                "shift": "P", "speed": "0.000", "reason": "P 挡且车速为 0",
                "checked_at": "2027-01-01T00:00:00Z", "duration_ms": 0.0,
            },
            "timings_ms": {"fake_backend": 0.0},
            "snapshot_duration_ms": 0.0,
        }

    def snapshot(self, group_ids):
        return copy.deepcopy(self.data)

    def parking_gate(self):
        return copy.deepcopy(self.data["parking_gate"])

    def _record(self, key, value=True):
        rec = self.data["recorded"]
        if value:
            rec[key] = 1
        else:
            rec.pop(key, None)

    def _record_group(self, gid, value=True):
        rec = self.data["recorded"]
        groups = list(rec.get("groups") or [])
        if value and gid not in groups:
            groups.append(gid)
        if not value and gid in groups:
            groups = [g for g in groups if g != gid]
        rec["groups"] = groups

    def apply_feature(self, kind, target=None, side=None):
        self.calls.append(("apply", kind, target, side))
        d = self.data
        if kind in ("car_patch_group", "car_patch_noelon"):
            gid = target or "noelon"
            d["car_patch"]["groups"][gid]["state"] = "on"
            d["car_patch"]["groups"][gid]["mounted"] = True
            self._record_group(gid, True)
        elif kind == "sr":
            d["sr"]["flags"].update(md_lib=True, md_zip=True, lib_patched=True, zip_patched=True)
            d["recorded"]["sr"] = int(side or 2)
        elif kind == "eap":
            d["eap_guard"] = True
            d["eap"]["flags"].update(
                eap_dir=True, eap_installed=True, eap_running=True, eap_disabled=False,
                eap_enhanced=True, eap_summon=True, eap_autopark=True,
                eap_vapi_gaveup=False,
            )
            self._record("eap", True)
        elif kind == "mcu":
            d["mcu"]["flags"].update(
                bind_mounted=True, flag_file=True, gui_guarded=True,
                live_ready=True, live_gated_off=True, live_cam_dv=True,
            )
            self._record("mcu", True)
            self._record("live", True)
        elif kind == "webcam_full":
            d["mcu"]["flags"]["webcam_full_ready"] = True
            d["mcu"]["raw"]["vapim"] = "yes"
            self._record("webcam_full", True)
        elif kind == "noflash":
            d["mcu"]["flags"]["noflash_ready"] = True
            self._record("noflash", True)
        elif kind == "live":
            d["mcu"]["flags"].update(live_gated_off=True, live_cam_dv=True)
            self._record("live", True)
        return {"ok": True, "msg": "fake apply", "steps": []}

    def revert_feature(self, kind, target=None, side=None):
        self.calls.append(("revert", kind, target, side))
        d = self.data
        if kind in ("car_patch_group", "car_patch_noelon"):
            gid = target or "noelon"
            d["car_patch"]["groups"][gid]["state"] = "off"
            d["car_patch"]["groups"][gid]["mounted"] = False
            self._record_group(gid, False)
        elif kind == "sr":
            d["sr"]["flags"].update(md_lib=False, md_zip=False, lib_patched=False, zip_patched=False)
            d["recorded"].pop("sr", None)
        elif kind == "eap":
            d["eap_guard"] = False
            d["eap"]["flags"].update(
                eap_installed=False, eap_running=False, eap_disabled=True,
                eap_enhanced=False, eap_summon=False, eap_autopark=False,
            )
            self._record("eap", False)
        elif kind == "mcu":
            d["mcu"]["flags"].update(
                bind_mounted=False, flag_file=False, gui_guarded=False,
                live_ready=False, live_gated_off=False, live_cam_dv=False,
                noflash_ready=False,
            )
            self._record("mcu", False)
            self._record("live", False)
            self._record("noflash", False)
        elif kind == "webcam_full":
            d["mcu"]["flags"].update(
                webcam_full_ready=False, bind_mounted=False, flag_file=False,
                gui_guarded=False, live_ready=False, live_gated_off=False,
                live_cam_dv=False, noflash_ready=False,
            )
            d["mcu"]["raw"]["vapim"] = ""
            for key in ("webcam_full", "mcu", "live", "noflash"):
                self._record(key, False)
        elif kind == "noflash":
            d["mcu"]["flags"]["noflash_ready"] = False
            self._record("noflash", False)
        elif kind == "live":
            d["mcu"]["flags"].update(live_gated_off=False, live_cam_dv=False)
            self._record("live", False)
        return {"ok": True, "msg": "fake revert", "steps": []}


class SzkManagerTests(unittest.TestCase):
    def setUp(self):
        self.backend = FakeSzkBackend()
        self.manager = szk_manager.Manager(
            ROOT / "apps/szk-patches/http/features.json", self.backend
        )

    def feature(self, result, fid):
        return next(item for item in result["features"] if item["id"] == fid)

    def test_status_reports_local_runtime_and_dependencies(self):
        status = self.manager.status()
        self.assertTrue(status["ok"])
        self.assertTrue(status["runtime_enabled"])
        self.assertEqual(status["runtime_mode"], "local")
        self.assertFalse(status["auto_restore_enabled"])
        self.assertFalse(status["post_apply_hold_enabled"])
        self.assertTrue(status["vehicle_state_observed"])
        self.assertEqual(status["state_source"], "vehicle_query")
        self.assertEqual(status["build_profile"], "amd30012")
        self.assertEqual(status["feature_count"], 13)
        self.assertTrue(status["parking_gate"]["ok"])
        self.assertEqual(status["status_timing"]["bridge_budget_ms"], 12000)
        self.assertIsInstance(status["status_duration_ms"], float)
        self.assertIn("modules_ms", status["status_timing"])
        for item in status["features"]:
            self.assertEqual(item["runtime_state"], "off", item["id"])
            self.assertFalse(item["enabled"], item["id"])
        self.assertTrue(self.feature(status, "eap")["can_apply"])
        for fid in ("mcu", "live", "webcam_full", "noflash"):
            item = self.feature(status, fid)
            self.assertFalse(item["can_apply"], fid)
            self.assertEqual(item["apply_block_code"], "eap_guard_required", fid)
        for fid in ("vent", "otahide", "fsd", "drivemodes30012", "theater30012", "summon30012", "sr", "noelon"):
            self.assertTrue(self.feature(status, fid)["can_apply"], fid)

    def test_dependency_chain_and_revert_order(self):
        self.assertFalse(self.manager.apply("mcu")["ok"])
        self.assertEqual(self.backend.calls, [])
        self.assertTrue(self.manager.apply("eap")["ok"])
        status = self.manager.status()
        self.assertTrue(self.feature(status, "eap")["enabled"])
        self.assertTrue(status["eap_guard_present"])

        self.assertTrue(self.manager.apply("mcu")["ok"])
        status = self.manager.status()
        self.assertTrue(self.feature(status, "mcu")["enabled"])
        self.assertTrue(self.feature(status, "live")["enabled"])
        self.assertEqual(self.feature(status, "live")["managed_by"], "mcu")
        self.assertFalse(self.feature(status, "live")["can_apply"])
        self.assertFalse(self.feature(status, "live")["can_revert"])

        self.assertTrue(self.manager.apply("webcam_full")["ok"])
        self.assertTrue(self.manager.apply("noflash")["ok"])
        self.assertEqual(self.manager.revert("mcu")["code"], "webcam_full_present")
        self.assertEqual(self.manager.revert("eap")["code"], "a_zone_present")
        self.assertTrue(self.manager.revert("noflash")["ok"])
        self.assertEqual(self.manager.revert("mcu")["code"], "webcam_full_present")
        reverted = self.manager.revert("webcam_full")
        self.assertTrue(reverted["ok"], reverted)
        self.assertIn("mcu", reverted["cascade_effects"])
        self.assertIn("live", reverted["cascade_effects"])
        status = self.manager.status()
        self.assertEqual(self.feature(status, "mcu")["runtime_state"], "off")
        self.assertTrue(self.manager.revert("eap")["ok"])

    def test_webcam_full_apply_blocks_mcu_and_live_standalone_blocks_mcu(self):
        self.assertTrue(self.manager.apply("eap")["ok"])
        self.assertTrue(self.manager.apply("webcam_full")["ok"])
        blocked = self.manager.apply("mcu")
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["code"], "webcam_full_present")
        self.assertTrue(self.manager.revert("webcam_full")["ok"])

        self.assertTrue(self.manager.apply("live")["ok"])
        blocked = self.manager.apply("mcu")
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["code"], "live_standalone_present")
        self.assertTrue(self.manager.revert("live")["ok"])
        self.assertTrue(self.manager.apply("mcu")["ok"])

    def test_manual_restore_requires_confirmation_and_excludes_eap_a_zone(self):
        self.backend.data["recorded"] = {
            "groups": ["vent", "noelon"],
            "sr": 2,
            "eap": 1,
            "mcu": 1,
            "live": 1,
            "webcam_full": 1,
            "noflash": 1,
        }
        self.backend.calls.clear()
        status = self.manager.status()
        self.assertFalse(status["auto_restore_enabled"])
        self.assertEqual(status["recovery"]["mode"], "manual_confirmed")
        candidates = status["recovery"]["manual_restore_candidates"]
        self.assertEqual(candidates, ["vent", "sr", "noelon"])
        for fid in ("eap", "mcu", "live", "webcam_full", "noflash"):
            self.assertIn(fid, status["recovery"]["excluded_from_manual_restore"])
        no_confirm = self.manager.restore("")
        self.assertFalse(no_confirm["ok"])
        self.assertEqual(no_confirm["code"], "confirmation_required")
        self.assertEqual(self.backend.calls, [])
        restored = self.manager.restore("confirm")
        self.assertTrue(restored["ok"], restored)
        self.assertEqual(
            [(kind, target) for _, kind, target, _ in self.backend.calls],
            [("car_patch_group", "vent"), ("sr", None), ("car_patch_noelon", "noelon")],
        )
        for forbidden in ("eap", "mcu", "live", "webcam_full", "noflash"):
            self.assertNotIn(forbidden, [target for _, _, target, _ in self.backend.calls if target])
        self.assertIn("eap", restored["excluded"])
        self.assertIn("mcu", restored["excluded"])

    def test_toggle_and_unsupported_build(self):
        toggled = self.manager.toggle("vent")
        self.assertTrue(toggled["ok"])
        status = self.manager.status()
        self.assertEqual(self.feature(status, "vent")["runtime_state"], "on")
        toggled = self.manager.toggle("vent")
        self.assertTrue(toggled["ok"])
        self.assertEqual(self.feature(self.manager.status(), "vent")["runtime_state"], "off")

        self.backend.data["build_profile"] = "default"
        self.backend.data["build_supported"] = False
        status = self.manager.status()
        self.assertFalse(status["build_supported"])
        for fid in ("vent", "eap", "mcu", "sr"):
            item = self.feature(status, fid)
            self.assertFalse(item["can_apply"], fid)
            self.assertFalse(item["can_revert"], fid)

    def test_cached_status_writes_timing_telemetry(self):
        with tempfile.TemporaryDirectory(prefix="plaidbox-szk-status-timing-") as td:
            old_data = os.environ.get("SZK_DATA_DIR")
            old_catalog = os.environ.get("SZK_CATALOG")
            os.environ["SZK_DATA_DIR"] = td
            os.environ["SZK_CATALOG"] = str(ROOT / "apps/szk-patches/http/features.json")
            try:
                result, code = szk_manager._cached_status(self.backend)
                self.assertEqual(code, 0, result)
                self.assertTrue(result["ok"])
                self.assertIn("status_timing", result)
                telemetry = json.loads(
                    (Path(td) / "status-timing.json").read_text(encoding="utf-8")
                )
                self.assertEqual(telemetry["status_timing"]["bridge_budget_ms"], 12000)
                self.assertIn("modules_ms", telemetry["status_timing"])
            finally:
                if old_data is None:
                    os.environ.pop("SZK_DATA_DIR", None)
                else:
                    os.environ["SZK_DATA_DIR"] = old_data
                if old_catalog is None:
                    os.environ.pop("SZK_CATALOG", None)
                else:
                    os.environ["SZK_CATALOG"] = old_catalog

    def test_queue_start_accepts_then_rejects_busy_without_spawning(self):
        with tempfile.TemporaryDirectory(prefix="plaidbox-szk-start-") as td:
            old_data = os.environ.get("SZK_DATA_DIR")
            old_catalog = os.environ.get("SZK_CATALOG")
            os.environ["SZK_DATA_DIR"] = td
            os.environ["SZK_CATALOG"] = str(ROOT / "apps/szk-patches/http/features.json")
            try:
                class _Proc:
                    pid = os.getpid()
                with mock.patch.object(szk_manager.subprocess, "Popen", return_value=_Proc()) as popen:
                    first, code = szk_manager._start_job("apply", "vent")
                    self.assertEqual(code, 0, first)
                    self.assertTrue(first["accepted"])
                    self.assertEqual(first["state"], "queued")
                    self.assertEqual(popen.call_count, 1)
                    second, code = szk_manager._start_job("revert", "vent")
                    self.assertEqual(code, 1)
                    self.assertEqual(second["code"], "busy")
                    self.assertEqual(popen.call_count, 1)
                    job = szk_manager._read_job()
                    self.assertEqual(job["action"], "apply")
                    self.assertEqual(job["state"], "queued")
            finally:
                if old_data is None:
                    os.environ.pop("SZK_DATA_DIR", None)
                else:
                    os.environ["SZK_DATA_DIR"] = old_data
                if old_catalog is None:
                    os.environ.pop("SZK_CATALOG", None)
                else:
                    os.environ["SZK_CATALOG"] = old_catalog

    def test_queue_worker_and_cached_status_while_busy(self):
        with tempfile.TemporaryDirectory(prefix="plaidbox-szk-queue-") as td:
            old_data = os.environ.get("SZK_DATA_DIR")
            old_catalog = os.environ.get("SZK_CATALOG")
            old_local_backend = sys.modules.get("local_backend")
            os.environ["SZK_DATA_DIR"] = td
            os.environ["SZK_CATALOG"] = str(ROOT / "apps/szk-patches/http/features.json")
            fake_module = types.ModuleType("local_backend")
            fake_module.LocalBackend = lambda: self.backend
            sys.modules["local_backend"] = fake_module
            try:
                job_id = "test-job"
                szk_manager._atomic_json(
                    szk_manager._job_path(),
                    {
                        "id": job_id, "state": "queued", "action": "apply",
                        "arg": "vent", "feature_id": "vent",
                        "requested_at": szk_manager.now_iso(),
                    },
                )
                self.assertEqual(szk_manager._run_worker(job_id), 0)
                job = szk_manager._read_job()
                self.assertEqual(job["state"], "succeeded", job)
                self.assertEqual(job["action"], "apply")
                self.assertTrue(job["result"]["ok"])

                base = self.manager.status()
                szk_manager._atomic_json(szk_manager._cache_path(), base)
                szk_manager._atomic_json(
                    szk_manager._job_path(),
                    {
                        "id": "running-job", "state": "running", "action": "apply",
                        "feature_id": "vent", "requested_at": szk_manager.now_iso(),
                        "worker_pid": os.getpid(),
                    },
                )
                cached, code = szk_manager._cached_status(None)
                self.assertEqual(code, 0)
                self.assertTrue(cached["ok"])
                self.assertTrue(cached["busy"])
                self.assertTrue(cached["status_stale"])
                self.assertEqual(cached["job"]["state"], "running")

                bad, code = szk_manager._start_job("restore", "")
                self.assertEqual(code, 2)
                self.assertEqual(bad["code"], "confirmation_required")
                bad, code = szk_manager._start_job("apply", "not-a-feature")
                self.assertEqual(code, 2)
                self.assertEqual(bad["code"], "unknown_feature")
            finally:
                sys.modules.pop("local_backend", None)
                if old_local_backend is not None:
                    sys.modules["local_backend"] = old_local_backend
                if old_data is None:
                    os.environ.pop("SZK_DATA_DIR", None)
                else:
                    os.environ["SZK_DATA_DIR"] = old_data
                if old_catalog is None:
                    os.environ.pop("SZK_CATALOG", None)
                else:
                    os.environ["SZK_CATALOG"] = old_catalog

    def test_parking_gate_is_diagnostic_and_never_blocks(self):
        gates = [
            {
                "ok": False, "code": "diagnostic", "reason_code": "shift_not_p",
                "shift": "D", "speed": "0.000", "reason": "当前挡位为 D，需 P 挡",
                "checked_at": "2027-01-01T00:00:00Z", "duration_ms": 1.0,
            },
            {
                "ok": False, "code": "diagnostic", "reason_code": "speed_not_zero",
                "shift": "P", "speed": "0.500", "reason": "当前车速为 0.500，需为 0",
                "checked_at": "2027-01-01T00:00:00Z", "duration_ms": 1.0,
            },
            {
                "ok": False, "code": "diagnostic", "reason_code": "lv_empty_output",
                "shift": "<invalid>", "speed": "<invalid>", "reason": "读取 VAPI_shiftState 返回空或格式无效",
                "checked_at": "2027-01-01T00:00:00Z", "duration_ms": 1.0,
            },
        ]
        for gate in gates:
            self.backend.data["parking_gate"] = copy.deepcopy(gate)
            status = self.manager.status()
            vent = self.feature(status, "vent")
            self.assertTrue(vent["can_apply"], gate)
            self.assertEqual(vent["apply_block_code"], "", gate)
            self.assertTrue(self.feature(status, "eap")["can_apply"], gate)
            self.assertTrue(status["parking_gate"]["diagnostic_only"])
            self.assertFalse(any("挡位" in w or "门控" in w for w in status["warnings"]), status["warnings"])
            self.assertTrue(self.manager.apply("vent")["ok"], gate)
            self.assertTrue(self.manager.revert("vent")["ok"], gate)
            self.backend.data["recorded"] = {"groups": ["vent"]}
            restored = self.manager.restore("confirm")
            self.assertTrue(restored["ok"], (gate, restored))
            self.assertEqual(restored["code"], "ok", (gate, restored))
            self.assertEqual(restored["parking_gate"].get("reason_code"), gate["reason_code"])
            self.backend.data["recorded"] = {}
            self.backend.data["car_patch"]["groups"]["vent"]["state"] = "off"
            self.backend.data["car_patch"]["groups"]["vent"]["mounted"] = False

    def test_startup_cleanup_handles_marker_and_worker_states(self):
        with tempfile.TemporaryDirectory(prefix="plaidbox-szk-startup-") as td:
            old_data = os.environ.get("SZK_DATA_DIR")
            os.environ["SZK_DATA_DIR"] = td
            try:
                marker = {"version": 1, "state": "active_job_preserved", "job_id": "j1"}
                szk_manager._atomic_json(szk_manager._uninstall_path(), marker)
                szk_manager._atomic_json(szk_manager._job_path(), {
                    "id": "j1", "state": "failed", "action": "apply",
                    "feature_id": "vent", "worker_pid": os.getpid(),
                })
                result, code = szk_manager._startup_cleanup()
                self.assertEqual(code, 0)
                self.assertTrue(result["blocker"])
                self.assertEqual(result["decision"], "blocker_active_job_preserved")
                self.assertTrue(szk_manager._uninstall_path().exists())

                szk_manager._atomic_json(szk_manager._uninstall_path(), {
                    "version": 1, "state": "worker_exited", "job_id": "j1",
                })
                szk_manager._atomic_json(szk_manager._job_path(), {
                    "id": "j1", "state": "running", "action": "apply",
                    "feature_id": "vent", "worker_pid": os.getpid(),
                })
                result, code = szk_manager._startup_cleanup()
                self.assertEqual(code, 0)
                self.assertTrue(result["blocker"])
                self.assertEqual(result["decision"], "blocker_worker_active")
                self.assertTrue(szk_manager._uninstall_path().exists())

                szk_manager._job_path().unlink()
                result, code = szk_manager._startup_cleanup()
                self.assertEqual(code, 0)
                self.assertFalse(result["blocker"])
                self.assertTrue(result["cleaned"])
                self.assertEqual(result["decision"], "cleared_worker_exited")
                self.assertFalse(szk_manager._uninstall_path().exists())
                self.assertFalse(szk_manager._job_path().exists())
                record = json.loads(
                    (Path(td) / "startup.json").read_text(encoding="utf-8")
                )
                self.assertEqual(record["decision"], "cleared_worker_exited")
                self.assertTrue(record["cleared_marker"])
            finally:
                if old_data is None:
                    os.environ.pop("SZK_DATA_DIR", None)
                else:
                    os.environ["SZK_DATA_DIR"] = old_data

    def test_status_and_restore_report_uninstall_marker(self):
        with tempfile.TemporaryDirectory(prefix="plaidbox-szk-uninstall-status-") as td:
            old_data = os.environ.get("SZK_DATA_DIR")
            os.environ["SZK_DATA_DIR"] = td
            try:
                szk_manager._atomic_json(
                    szk_manager._uninstall_path(),
                    {"version": 1, "state": "active_job_preserved", "job_id": "j"},
                )
                self.backend.data["recorded"] = {"groups": ["vent"]}
                status = self.manager.status()
                self.assertTrue(status["uninstall_pending"])
                self.assertEqual(status["uninstall_state"], "active_job_preserved")
                self.assertFalse(self.feature(status, "vent")["can_apply"])
                self.assertEqual(self.feature(status, "vent")["apply_block_code"], "uninstall_pending")
                self.assertEqual(self.manager.restore("confirm")["code"], "uninstall_requested")
                self.assertEqual(self.backend.calls, [])
            finally:
                if old_data is None:
                    os.environ.pop("SZK_DATA_DIR", None)
                else:
                    os.environ["SZK_DATA_DIR"] = old_data

    def test_restore_stops_at_safe_boundary_after_uninstall_marker(self):
        with tempfile.TemporaryDirectory(prefix="plaidbox-szk-restore-uninstall-") as td:
            old_data = os.environ.get("SZK_DATA_DIR")
            os.environ["SZK_DATA_DIR"] = td
            try:
                self.backend.data["recorded"] = {"groups": ["vent", "otahide"]}
                original_apply = self.backend.apply_feature

                def apply_then_mark(kind, target=None, side=None):
                    out = original_apply(kind, target, side)
                    szk_manager._atomic_json(
                        szk_manager._uninstall_path(),
                        {"version": 1, "state": "active_job_preserved", "job_id": "restore-job"},
                    )
                    return out

                self.backend.apply_feature = apply_then_mark
                result = self.manager.restore("confirm")
                self.assertEqual(result["code"], "uninstall_requested")
                self.assertEqual(len(result["results"]), 1)
                self.assertEqual(result["results"][0]["feature_id"], "vent")
                self.assertEqual(
                    [(kind, target) for _, kind, target, _ in self.backend.calls],
                    [("car_patch_group", "vent")],
                )
                self.assertTrue(result["aborted"])
            finally:
                if old_data is None:
                    os.environ.pop("SZK_DATA_DIR", None)
                else:
                    os.environ["SZK_DATA_DIR"] = old_data

    def test_unknown_state_blocks_and_errors_are_visible(self):
        self.backend.data["car_patch"] = {"ok": True, "groups": {
            gid: {"state": "unknown"} for gid in FakeSzkBackend.CAR_GROUPS
        }}
        status = self.manager.status()
        vent = self.feature(status, "vent")
        self.assertEqual(vent["runtime_state"], "unknown")
        self.assertFalse(vent["can_apply"])
        self.assertEqual(vent["apply_block_code"], "state_unknown")
        self.assertEqual(self.manager.apply("vent")["code"], "state_unknown")


class SzkParkingGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="plaidbox-szk-gate-")
        self.root = Path(self.tmp.name)
        self.lv = self.root / "lv"
        write_exec(
            self.lv,
            r"""#!/bin/sh
case "${1:-}" in
  VAPI_shiftState) printf '%s\n' "${SZK_FAKE_SHIFT:-}" ;;
  VAPI_vehicleSpeed) printf '%s\n' "${SZK_FAKE_SPEED:-}" ;;
  *) exit 7 ;;
esac
""",
        )
        self.gate = local_backend.ParkingGate(lv_bin=str(self.lv), timeout=2)

    def tearDown(self):
        self.tmp.cleanup()

    def check(self, shift, speed):
        with mock.patch.dict(os.environ, {
            "SZK_FAKE_SHIFT": shift, "SZK_FAKE_SPEED": speed,
        }, clear=False):
            return self.gate.check()

    def test_default_path_and_quoted_values(self):
        self.assertEqual(local_backend.LV_BIN, "/usr/local/bin/lv")
        for shift, speed in (
            ('"P"', '"0.000"'),
            ("P", "0"),
            ("'P'", "'+0.000'"),
            ('  "P"\r', '  "0.0"\r'),
        ):
            result = self.check(shift, speed)
            self.assertTrue(result["ok"], (shift, speed, result))
            self.assertEqual(result["code"], "ok")
            self.assertEqual(result["shift"], "P")

    def test_non_p_and_nonzero_speed_are_diagnostic_only(self):
        result = self.check('"D"', '"0.000"')
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "diagnostic")
        self.assertEqual(result["reason_code"], "shift_not_p")
        result = self.check('"P"', '"0.500"')
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "diagnostic")
        self.assertEqual(result["reason_code"], "speed_not_zero")
        result = self.check('"P"', '"-0.001"')
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "diagnostic")
        self.assertEqual(result["reason_code"], "speed_not_zero")
        invalid = self.check('"<invalid>"', '"<invalid>"')
        self.assertFalse(invalid["ok"])
        self.assertEqual(invalid["code"], "diagnostic")
        self.assertEqual(invalid["reason_code"], "shift_not_p")

    def test_missing_binary_and_empty_output_are_diagnostic_only(self):
        missing = local_backend.ParkingGate(lv_bin=str(self.root / "no-lv"), timeout=1).check()
        self.assertFalse(missing["ok"])
        self.assertEqual(missing["code"], "diagnostic")
        self.assertEqual(missing["reason_code"], "lv_missing")
        empty = self.check('"P"', '')
        self.assertFalse(empty["ok"])
        self.assertEqual(empty["code"], "diagnostic")
        self.assertEqual(empty["reason_code"], "lv_empty_output")

    def test_local_backend_applies_and_reverts_despite_failed_gate(self):
        class FailingGate:
            def check(self):
                return {
                    "ok": False, "code": "diagnostic", "reason_code": "lv_empty_output",
                    "shift": "<invalid>", "speed": "<invalid>", "reason": "读取 VAPI_shiftState 返回空或格式无效",
                }
        calls = []
        backend = object.__new__(local_backend.LocalBackend)
        backend._parking_gate = FailingGate()
        backend.car_patch = types.SimpleNamespace(
            KINDS={"vent"},
            apply_lib=lambda target, restart=True: (calls.append(("apply", target)), {"ok": True, "msg": "applied"})[1],
            revert_lib=lambda target: (calls.append(("revert", target)), {"ok": True, "msg": "reverted"})[1],
        )
        applied = backend.apply_feature("car_patch_group", "vent")
        self.assertTrue(applied["ok"], applied)
        reverted = backend.revert_feature("car_patch_group", "vent")
        self.assertTrue(reverted["ok"], reverted)
        self.assertEqual(calls, [("apply", "vent"), ("revert", "vent")])
        self.assertFalse(backend.parking_gate()["ok"])
        self.assertEqual(backend.parking_gate()["code"], "diagnostic")

    def test_snapshot_reports_gate_and_per_module_timings(self):
        class OkGate:
            def check(self):
                return {"ok": True, "code": "ok", "reason_code": "ok",
                        "shift": "P", "speed": "0.000", "reason": "P 挡且车速为 0",
                        "duration_ms": 0.1}
        backend = object.__new__(local_backend.LocalBackend)
        backend._parking_gate = OkGate()
        backend.car_patch = types.SimpleNamespace(
            PROFILE_AMD30012="amd30012",
            status=lambda ids: {"ok": True, "groups": {gid: {"state": "off"} for gid in ids}},
            _refresh_profile=lambda vars_: "amd30012",
        )
        backend.mcu_mod = types.SimpleNamespace(
            status=lambda: {"ok": True},
            ssh_ok=lambda cmd, timeout=20: (True, "patched-sha", ""),
        )
        backend.eap_mod = types.SimpleNamespace(
            status=lambda: {"ok": True},
            AMD30012_LIB="/libQtCarUtils.so.1.0.0",
            AMD30012_PATCHED_SHA="patched-sha",
        )
        backend.sr_enhance = types.SimpleNamespace(status=lambda: {"ok": True})
        backend.trs_state = types.SimpleNamespace(get=lambda: {})
        snapshot = backend.snapshot(["vent"])
        self.assertTrue(snapshot["parking_gate"]["ok"])
        self.assertTrue(snapshot["eap_guard"])
        class FailingGate:
            def check(self):
                return {"ok": False, "code": "diagnostic", "reason_code": "shift_not_p",
                        "shift": "D", "speed": "0.000", "reason": "当前挡位为 D，需 P 挡",
                        "duration_ms": 0.1}
        backend._parking_gate = FailingGate()
        snapshot = backend.snapshot(["vent"])
        self.assertFalse(snapshot["parking_gate"]["ok"])
        self.assertEqual(snapshot["parking_gate"]["code"], "diagnostic")
        self.assertFalse(any(e.get("module") == "parking_gate" for e in snapshot["errors"]))
        self.assertGreaterEqual(snapshot["snapshot_duration_ms"], 0.0)
        for module in (
            "car_patch", "mcu", "eap", "sr", "trs_state",
            "build_profile", "eap_guard", "parking_gate",
        ):
            self.assertIn(module, snapshot["timings_ms"])


class SzkRuntimeSecurityTests(unittest.TestCase):
    def test_packaged_runtime_is_local_only_and_restore_hold_is_removed(self):
        runtime = ROOT / "apps/szk-patches/runtime/szk"
        text = "\n".join(p.read_text(encoding="utf-8") for p in runtime.glob("*.py"))
        for forbidden in ("root@100.118.39.82", "tailscale", "import sshkey", "ssh-keygen"):
            self.assertNotIn(forbidden, text)
        restore = (runtime / "restore.py").read_text(encoding="utf-8")
        self.assertNotIn('run_step("EAP 最终保持"', restore)
        self.assertNotIn("eap_mod.reassert_vapi()", restore)
        self.assertIn("eap_mod.apply(do_autostart=False)", restore)
        eap = (runtime / "eap_mod.py").read_text(encoding="utf-8")
        self.assertIn("def apply(do_autostart=False):", eap)

    def test_mcu_mod_executes_local_shell_and_refuses_without_sz_local(self):
        runtime = ROOT / "apps/szk-patches/runtime/szk"
        code = "import mcu_mod; print(repr(mcu_mod.ssh('printf LOCAL_OK', 5)))"
        env = os.environ.copy()
        env["PYTHONPATH"] = str(runtime)
        env["SZ_LOCAL"] = "1"
        ok = run([sys.executable, "-c", code], env=env, text=True, capture_output=True)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertIn("'LOCAL_OK'", ok.stdout)
        env.pop("SZ_LOCAL", None)
        refused = run([sys.executable, "-c", code], env=env, text=True, capture_output=True)
        self.assertEqual(refused.returncode, 0, refused.stderr)
        self.assertIn("SZ_LOCAL=1 is required", refused.stdout)
        self.assertNotIn("'LOCAL_OK'", refused.stdout)
        refused_local = run(
            [sys.executable, "-c", "import mcu_mod; print(mcu_mod.pull_bin()['ok'])"],
            env=env, text=True, capture_output=True,
        )
        self.assertEqual(refused_local.returncode, 0, refused_local.stderr)
        self.assertIn("False", refused_local.stdout)


class AllPlayLifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build_tmp = tempfile.TemporaryDirectory(prefix="plaidbox-allplay-build-")
        cls.build_dir = Path(cls.build_tmp.name)
        app_source = cls.build_dir / "app-source"
        shutil.copytree(ROOT / "apps/allplay", app_source)
        cls.package = run(
            [
                sys.executable, str(ROOT / "scripts/build_app.py"), str(app_source),
                "--out-dir", str(cls.build_dir / "dist"), "--skip-source",
            ],
            cwd=ROOT,
            text=True,
            capture_output=True,
        )
        if cls.package.returncode != 0:
            raise AssertionError(cls.package.stderr)
        package_path = Path(json.loads(cls.package.stdout)["package"])
        unpack = cls.build_dir / "unpack"
        with tarfile.open(package_path, "r:gz") as tf:
            tf.extractall(unpack, filter="data")
        cls.app_template = unpack / "tesla-plaidbox.allplay"

    @classmethod
    def tearDownClass(cls):
        cls.build_tmp.cleanup()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="plaidbox-allplay-run-")
        self.root = Path(self.tmp.name)
        self.app = self.root / "app"
        shutil.copytree(self.app_template, self.app)
        payload = self.app / "payload/allplay-tesla-deploy.tar.gz"
        payload.parent.mkdir(parents=True, exist_ok=True)
        make_fake_payload(payload)
        (self.app / "payload.sha256").write_text(digest(payload) + "\n", encoding="utf-8")
        fakebin = self.root / "fakebin"
        make_fake_commands(fakebin)
        (self.root / "fake").mkdir(parents=True, exist_ok=True)
        (self.root / "fake/gear").write_text("P\n", encoding="utf-8")
        (self.root / "fake/speed").write_text("0.000\n", encoding="utf-8")
        self.env = os.environ.copy()
        self.env["PATH"] = str(fakebin) + os.pathsep + self.env.get("PATH", "")
        self.env["ALLPLAY_TEST_ROOT"] = str(self.root)
        self.env["PLAIDBOX_APP_DIR"] = str(self.app)
        self.env["ALLPLAY_TEST_LV_BIN"] = str(fakebin / "lv")
        self.helper_path = self.app / "backend/helper.sh"

    def tearDown(self):
        pidfile = self.root / "fake/sv.pid"
        if pidfile.is_file():
            try:
                os.kill(int(pidfile.read_text().strip()), signal.SIGKILL)
            except (ValueError, ProcessLookupError, PermissionError):
                pass
        self.tmp.cleanup()

    def helper(self, action: str, *args: str):
        result = run(
            ["/bin/bash", str(self.helper_path), action, *args],
            env=self.env,
            text=True,
            capture_output=True,
        )
        try:
            data = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise AssertionError(f"helper did not return JSON: {result.stdout!r} {result.stderr!r}") from exc
        return result, data

    def status(self):
        result, data = self.helper("status")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(data["ok"], data)
        return data

    def wait_state(self, wanted: set[str], timeout: float = 20.0):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            last = self.status()
            if last["state"] in wanted:
                return last
            time.sleep(0.2)
        self.fail(f"state did not reach {wanted}; last status: {json.dumps(last, ensure_ascii=False)}")

    def test_start_stop_restart_and_radio(self):
        initial = self.status()
        self.assertEqual(initial["state"], "stopped")
        self.assertFalse(initial["active"])
        self.assertFalse(initial["deployed"])
        self.assertFalse(initial["user_started"])

        # Fresh install/boot auto-starts AllPlay without a control page.
        result, data = self.helper("__service-boot")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(data["ok"])
        self.assertTrue(data["accepted"], data)
        self.wait_state({"running"})
        self.assertTrue(self.status()["active"])

        # An explicit start is no longer blocked by D gear / nonzero speed /
        # invalid lv output; these values are not read by the controller.
        (self.root / "fake/gear").write_text("D\n", encoding="utf-8")
        (self.root / "fake/speed").write_text("0.500\n", encoding="utf-8")
        result, data = self.helper("start")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(data["ok"] and data["accepted"])
        running = self.wait_state({"running"})
        self.assertTrue(running["active"])
        self.assertTrue(running["deployed"])
        self.assertTrue(running["service_running"])
        self.assertTrue(running["user_started"])
        self.assertGreater(running["pids"]["rootd"], 1)
        self.assertNotEqual(running["state"], "park_required")
        self.assertTrue((self.root / "tmp/allplay-tesla/restart_media.sh").is_file())
        self.assertTrue((self.root / "run/allplay-manager/allplayctl.sh").is_file())

        result, data = self.helper("radio", "bluetooth", "on")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(data["ok"], data)
        request_log = (self.root / "fake/rootd-request.log").read_text(encoding="utf-8")
        self.assertIn("--request bluetooth on", request_log)
        result, data = self.helper("radio", "hotspot", "off")
        self.assertTrue(data["ok"], data)
        # Match the bridge's single-string helper_args form for a two-argument action.
        logs_result = run(
            ["/bin/bash", str(self.helper_path), "logs rootd"],
            env=self.env,
            text=True,
            capture_output=True,
        )
        self.assertEqual(logs_result.returncode, 0, logs_result.stderr)
        self.assertTrue(json.loads(logs_result.stdout)["ok"])

        radio_state = self.root / "run/allplay-rootd.state"
        radio_state.write_text("v5 1 0 0 0 0 0 1 0 0\n", encoding="utf-8")
        status = self.status()
        self.assertEqual(status["radio"]["bluetooth"], "on")
        self.assertEqual(status["radio"]["hotspot"], "off")
        self.assertEqual(status["radio"]["va_block"], "on")
        self.assertEqual(status["radio"]["sim_share"], "off")
        self.assertFalse(status["radio"]["mfi_missing"])
        self.assertTrue(status["radio"]["pending"] == "")
        result, data = self.helper("radio", "va-block", "off")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(data["ok"], data)
        result, data = self.helper("radio", "sim-share", "on")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(data["ok"], data)
        request_log = (self.root / "fake/rootd-request.log").read_text(encoding="utf-8")
        self.assertIn("--request va-block off", request_log)
        self.assertIn("--request sim-share on", request_log)
        radio_state.write_text("v5 1 0 0 0 0 0 1 0 0\n", encoding="utf-8")

        t0 = time.time()
        result, data = self.helper("stop")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(data["ok"] and data["accepted"])
        stopped = self.wait_state({"stopped"})
        self.assertFalse(stopped["active"])
        self.assertEqual(stopped["desired"], "stopped")
        self.assertTrue((self.root / "opt/games/usr/appstore/var/tesla-plaidbox.allplay/user-stopped").is_file())
        self.assertLess(time.time() - t0, 10)

        # The boot hook must not override a user-requested stop.
        result, data = self.helper("__service-boot")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(data["accepted"])
        self.assertEqual(data["code"], "user_stopped")
        time.sleep(0.6)
        self.assertEqual(self.status()["state"], "stopped")

        (self.root / "fake/gear").write_text("<invalid>\n", encoding="utf-8")
        (self.root / "fake/speed").write_text("<invalid>\n", encoding="utf-8")
        result, data = self.helper("start")
        self.assertTrue(data["ok"] and data["accepted"])
        self.wait_state({"running"})
        # Restart is not blocked by D gear / nonzero speed either.
        (self.root / "fake/gear").write_text("D\n", encoding="utf-8")
        (self.root / "fake/speed").write_text("0.500\n", encoding="utf-8")
        restart_before = len((self.root / "fake/restart.log").read_text(encoding="utf-8").splitlines())
        result, data = self.helper("restart")
        self.assertTrue(data["ok"] and data["accepted"])
        self.wait_state({"running"})
        deadline = time.time() + 10
        while time.time() < deadline:
            lines = (self.root / "fake/restart.log").read_text(encoding="utf-8").splitlines()
            if len(lines) > restart_before:
                break
            time.sleep(0.2)
        self.assertGreater(len((self.root / "fake/restart.log").read_text(encoding="utf-8").splitlines()), restart_before)

        result, data = self.helper("on-stop")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(data["ok"])
        self.wait_state({"stopped"})
        self.assertFalse((self.root / "opt/games/usr/appstore/var/tesla-plaidbox.allplay/user-stopped").exists())
        # A new companion service boot waits for the lifecycle stop and then
        # starts AllPlay again even when gear/speed are D / nonzero.
        (self.root / "fake/gear").write_text("D\n", encoding="utf-8")
        (self.root / "fake/speed").write_text("0.500\n", encoding="utf-8")
        result, data = self.helper("__service-boot")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(data["ok"] and data["accepted"], data)
        self.wait_state({"running"})

    def test_restart_cleans_stale_overlay_mount(self):
        result, data = self.helper("start")
        self.assertTrue(data["ok"] and data["accepted"])
        self.wait_state({"running"})
        mountinfo = self.root / "proc/self/mountinfo"
        mountinfo.parent.mkdir(parents=True, exist_ok=True)
        target = self.root / "usr/tesla/UI/apps"
        mountinfo.write_text(
            f"101 1 0:22 /allplay-tesla/ui-apps//deleted {target} rw,relatime - tmpfs tmpfs rw\n",
            encoding="utf-8",
        )
        result, data = self.helper("restart")
        self.assertTrue(data["ok"] and data["accepted"], data)
        deadline = time.time() + 15
        umount_log = self.root / "fake/umount.log"
        while time.time() < deadline:
            if umount_log.is_file() and str(target) in umount_log.read_text(encoding="utf-8"):
                break
            time.sleep(0.2)
        else:
            self.fail("stale overlay mount was not unmounted")
        self.wait_state({"running"})

    def test_uninstall_cleans_runtime_and_restores_runit_links(self):
        result, data = self.helper("start")
        self.assertTrue(data["ok"] and data["accepted"])
        self.wait_state({"running"})
        old_pid = int((self.root / "fake/sv.pid").read_text().strip())

        runtime_mode = self.root / "run/allplay-tesla/run-modes/front"
        original_mode = self.root / "etc/sv/run-modes/front"
        runtime_mode.mkdir(parents=True)
        original_mode.mkdir(parents=True)
        runit = self.root / "run/runit/runsvdir"
        runit.mkdir(parents=True)
        for name in ("front", "current"):
            (runit / name).symlink_to(runtime_mode)
        (self.root / "etc/sv/run-modes/default").mkdir(parents=True)
        (runit / "default").symlink_to(runtime_mode)

        target = self.root / "usr/tesla/UI/apps"
        target.mkdir(parents=True)
        deploy_overlay = self.root / "tmp/allplay-tesla/ui-apps"
        deploy_overlay.mkdir(parents=True)
        mountinfo = self.root / "proc/self/mountinfo"
        mountinfo.parent.mkdir(parents=True)
        mountinfo.write_text(
            f"101 1 0:22 /allplay-tesla/ui-apps {target} rw,relatime - tmpfs tmpfs rw\n",
            encoding="utf-8",
        )

        result, data = self.helper("on-uninstall")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(data["ok"] and data["accepted"])
        cleanup_log = self.root / "var/log/plaidbox-allplay-cleanup.log"
        deadline = time.time() + 20
        while time.time() < deadline:
            if cleanup_log.is_file() and "SUCCESS" in cleanup_log.read_text(encoding="utf-8", errors="replace"):
                break
            time.sleep(0.2)
        else:
            self.fail("uninstall cleanup did not reach SUCCESS")

        self.assertFalse((self.root / "tmp/allplay-tesla").exists())
        self.assertFalse((self.root / "run/allplay-tesla").exists())
        self.assertFalse((self.root / "run/allplay-manager").exists())
        with self.assertRaises(ProcessLookupError):
            os.kill(old_pid, 0)
        for name in ("front", "current", "default"):
            self.assertEqual(os.readlink(runit / name), str(original_mode))
        self.assertIn(str(target), (self.root / "fake/umount.log").read_text(encoding="utf-8"))
        self.assertFalse((self.root / "opt/games/usr/appstore/var/tesla-plaidbox.allplay").exists())

    def test_status_reports_version_and_phase_with_restricted_jq(self):
        fakebin = self.root / "restricted-bin"
        make_restricted_jq(fakebin)
        self.env["PATH"] = str(fakebin) + os.pathsep + self.env["PATH"]
        expected_version = json.loads((self.app / "tpkg.json").read_text(encoding="utf-8"))["version"]

        result, data = self.helper("start")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(data["ok"] and data["accepted"], data)
        running = self.wait_state({"running"})
        self.assertEqual(running["version"], expected_version)
        self.assertEqual(running["phase"], "running")
        self.assertEqual(running["state"], "running")


if __name__ == "__main__":
    unittest.main(verbosity=2)
