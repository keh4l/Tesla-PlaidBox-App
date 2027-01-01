#!/usr/bin/env python3
"""Local contract and lifecycle tests for the PlaidBox app packages.

No vehicle, SSH, systemd/runit, or host runtime path is touched. The AllPlay
lifecycle test uses a temporary root, a synthetic deploy archive, and fake
sv/umount commands. The SZK test only exercises its local skeleton contract.
"""
from __future__ import annotations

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
import unittest
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlparse

ROOT = Path(__file__).resolve().parent.parent.parent
APP_IDS = ("tesla-plaidbox.allplay", "tesla-plaidbox.szk-patches")
ALLPLAY_PAYLOAD_SHA = "ecaf7257e4447a1c0ec4100d11cf9dbb8c6450697e5537812063faf16d5d8c2c"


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
            self.assertEqual(entry["compatibility"]["fw_min"], "2026.26.300.12")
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
                if app_id == "tesla-plaidbox.allplay":
                    payload = tf.extractfile(
                        f"{app_id}/payload/allplay-tesla-deploy.tar.gz"
                    ).read()
                    self.assertEqual(hashlib.sha256(payload).hexdigest(), ALLPLAY_PAYLOAD_SHA)
                    expected_hash = tf.extractfile(f"{app_id}/payload.sha256").read().decode().strip()
                    self.assertEqual(expected_hash, ALLPLAY_PAYLOAD_SHA)
                else:
                    self.assertFalse(any("reference/szk" in name for name in names))
                    for forbidden in ("car_patch.py", "restore.py", "mcu_mod.py", "eap_mod.py", "szk-python"):
                        self.assertFalse(any(forbidden in name for name in names), forbidden)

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
                self.assertGreaterEqual(js.count("Ready + P 挡"), 3)
        features = json.loads(
            (ROOT / "apps/szk-patches/http/features.json").read_text(encoding="utf-8")
        )
        self.assertEqual(features["schema"], "plaidbox-szk-feature-catalog/v1")
        self.assertFalse(features["runtime_enabled"])
        self.assertFalse(features["auto_restore_enabled"])
        self.assertFalse(features["post_apply_hold_enabled"])
        ids = [f["id"] for f in features["features"]]
        for required in (
            "vent", "otahide", "fsd", "drivemodes30012", "theater30012",
            "summon30012", "sr", "eap", "mcu", "webcam_full", "noflash",
            "live", "noelon",
        ):
            self.assertIn(required, ids)
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all(item["runtime_supported"] is False for item in features["features"]))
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


class SkeletonTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="plaidbox-szk-test-")
        self.root = Path(self.tmp.name)
        self.env = os.environ.copy()
        self.env["SZK_TEST_ROOT"] = str(self.root)
        self.env["PLAIDBOX_APP_DIR"] = str(ROOT / "apps/szk-patches")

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

    def test_status_is_read_only_and_runtime_disabled(self):
        result, data = self.helper("status")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(data["ok"])
        self.assertFalse(data["runtime_enabled"])
        self.assertFalse(data["auto_restore_enabled"])
        self.assertFalse(data["post_apply_hold_enabled"])
        self.assertFalse(data["vehicle_state_observed"])
        self.assertEqual(data["state_source"], "catalog_stub")
        self.assertEqual(data["feature_count"], len(data["features"]))
        self.assertTrue(all(not feature["enabled"] for feature in data["features"]))
        self.assertTrue(all(feature["runtime_state"] == "disabled" for feature in data["features"]))
        self.assertEqual(list(self.root.iterdir()), [])

    def test_apply_revert_switch_are_explicit_noops(self):
        for action in ("apply", "revert", "subswitch-on", "subswitch-off", "subswitch-toggle"):
            result, data = self.helper(action, "eap")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(data["ok"])
            self.assertEqual(data["code"], "runtime_disabled")
            self.assertEqual(data["feature_id"], "eap")
            self.assertFalse(data.get("applied", False))
            self.assertFalse(data.get("reverted", False))
        # The bridge passes helper_args as a single whitespace-containing arg.
        result = run(
            ["/bin/bash", str(ROOT / "apps/szk-patches/backend/helper.sh"), "apply eap"],
            env=self.env,
            text=True,
            capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["code"], "runtime_disabled")
        result, data = self.helper("apply", "not-a-feature")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(data["code"], "unknown_feature")
        self.assertEqual(list(self.root.iterdir()), [])

    def test_uninstall_never_touches_vehicle_state_sentinel(self):
        sentinel = self.root / "home/tesla/.trs_state.json"
        sentinel.parent.mkdir(parents=True)
        sentinel.write_text('{"groups":["vent"]}\n', encoding="utf-8")
        before = sentinel.read_bytes()
        result, data = self.helper("on-uninstall")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(data["ok"])
        self.assertFalse(data["removed_runtime_state"])
        self.assertEqual(sentinel.read_bytes(), before)
        self.assertEqual(list(self.root.rglob("restore.py")), [])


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
        self.assertEqual(initial["state"], "awaiting_user")
        self.assertFalse(initial["active"])
        self.assertFalse(initial["deployed"])
        self.assertFalse(initial["user_started"])

        # First service boot after a fresh install must not start AllPlay.
        result, data = self.helper("__service-boot")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(data["ok"])
        self.assertFalse(data["accepted"])
        self.assertEqual(data["code"], "awaiting_user_start")
        time.sleep(0.5)
        self.assertEqual(self.status()["state"], "awaiting_user")
        self.assertFalse((self.root / "fake/restart.log").exists())

        # An explicit start is gated on P + zero speed.
        (self.root / "fake/gear").write_text("D\n", encoding="utf-8")
        result, data = self.helper("start")
        self.assertEqual(result.returncode, 1)
        self.assertFalse(data["ok"])
        self.assertEqual(data["code"], "park_required")
        self.assertEqual(self.status()["state"], "park_required")
        self.assertFalse((self.root / "fake/restart.log").exists())
        (self.root / "fake/gear").write_text("P\n", encoding="utf-8")

        result, data = self.helper("start")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(data["ok"] and data["accepted"])
        running = self.wait_state({"running"})
        self.assertTrue(running["active"])
        self.assertTrue(running["deployed"])
        self.assertTrue(running["service_running"])
        self.assertTrue(running["user_started"])
        self.assertGreater(running["pids"]["rootd"], 1)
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
        self.assertTrue(status["radio"]["pending"] == "")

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

        result, data = self.helper("start")
        self.assertTrue(data["ok"] and data["accepted"])
        self.wait_state({"running"})
        # Restart has the same park gate and leaves the running instance intact
        # when the gate rejects the request.
        (self.root / "fake/gear").write_text("D\n", encoding="utf-8")
        result, data = self.helper("restart")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(data["code"], "park_required")
        self.assertEqual(self.status()["state"], "running")
        (self.root / "fake/gear").write_text("P\n", encoding="utf-8")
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
        # A new companion service boot must wait for the lifecycle stop, then
        # require P before it may start AllPlay again.
        (self.root / "fake/gear").write_text("D\n", encoding="utf-8")
        result, data = self.helper("__service-boot")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(data["ok"])
        self.assertFalse(data["accepted"])
        self.assertEqual(data["code"], "park_required")
        self.assertEqual(self.status()["state"], "park_required")
        (self.root / "fake/gear").write_text("P\n", encoding="utf-8")
        result, data = self.helper("__service-boot")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(data["ok"] and data["accepted"], data)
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
            f"101 1 8:1 / {target} rw - ext4 {deploy_overlay} rw\n",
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
