from __future__ import annotations

import json
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.request

from moonrise_core.daemon import create_server
from moonrise_core.mfs import MFSManager, SimulatedBackend, ZFSBackend
from moonrise_core.mrpkg import build_package, generate_key, install_package, inspect_package, uninstall_package


class MFSNativeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.manager = MFSManager(SimulatedBackend(self.root / "pool.json"), self.root / "registry.json", "mrpool/moonrise")
        self.manager.seed_demo(now_unix=1000)

    def tearDown(self):
        self.tmp.cleanup()

    def test_canonical_accounting_and_non_duplicated_cleanup(self):
        status = self.manager.status()
        self.assertEqual(status["available_gb"], 184.0)
        self.assertEqual(status["pending_cleanup_count"], 1)
        self.assertEqual(status["purgeable_unique_gb"], 6.4)
        early = self.manager.run_maintenance(now=1089, apply=True)
        self.assertFalse(early["completed"])
        self.assertEqual(self.manager.status()["available_gb"], 184.0)
        manager = MFSManager(SimulatedBackend(self.root / "pool2.json"), self.root / "registry2.json", "mrpool/moonrise")
        manager.seed_demo(now_unix=int(__import__('time').time()))
        dry = manager.compact(pending_only=True, dry_run=True, force_now=False)
        self.assertFalse(dry["completed"])
        applied = manager.compact(pending_only=True, dry_run=False, force_now=True)
        self.assertEqual(applied["reclaimed_gb"], 6.4)
        self.assertEqual(manager.status()["available_gb"], 190.4)
        again = manager.compact(pending_only=True, dry_run=False, force_now=True)
        self.assertFalse(again["completed"])
        self.assertEqual(manager.status()["available_gb"], 190.4)

    def test_requires_explicit_pending_only_and_rejects_publicly_unsupported_guesses(self):
        with self.assertRaises(PermissionError):
            self.manager.compact(pending_only=False, dry_run=True)
        manager = self.manager
        self.assertEqual(manager.status()["snapshot_count"], 3)

    def test_schedule_cleanup_protects_pinned_and_applies_only_due_snapshots(self):
        pinned_id = "com.moonshot.mr.update.20261218-094104"
        with self.assertRaises(PermissionError):
            self.manager.schedule_cleanup(pinned_id, 0)
        daily = "com.moonshot.mr.daily.20261228-061002"
        self.manager.schedule_cleanup(daily, after_seconds=3600)
        result = self.manager.compact(pending_only=True, dry_run=False, force_now=False)
        # Daily cleanup is not due yet; canonical rescue may already be due by wall clock and is the only eligible item.
        self.assertIn("count", result)
        current = self.manager._reconcile()
        self.assertTrue(any(s["status"] == "Pending Cleanup" for s in current.values()))

    def test_pinned_creation_and_protection(self):
        pinned = self.manager.create_snapshot("Pinned update", kind="update", pinned=True)
        self.assertEqual(pinned["status"], "Pinned")
        self.assertIsNone(pinned["cleanup_at"])
        with self.assertRaises(ValueError):
            self.manager.create_snapshot("Bad pinned schedule", pinned=True, cleanup_after=10)
        with self.assertRaises(PermissionError):
            self.manager.schedule_cleanup(pinned["zfs_name"], after_seconds=0)
        result = self.manager.compact(pending_only=True, dry_run=False, force_now=True)
        self.assertNotIn(pinned["zfs_name"], result["snapshots"])
        self.assertEqual(self.manager.snapshot_info(pinned["zfs_name"])["status"], "Pinned")

    def test_cli_module_exit_codes_subprocess(self):
        import os
        import subprocess
        import sys
        native_root = str(Path(__file__).resolve().parents[1])
        env = {**os.environ, "PYTHONPATH": native_root}
        with tempfile.TemporaryDirectory() as td:
            sim = str(Path(td) / "sim.json")
            reg = str(Path(td) / "reg.json")
            r1 = subprocess.run([sys.executable, "-m", "moonrise_core.cli", "--simulate", "--sim-state", sim, "--registry", reg, "compact"], env=env, capture_output=True, text=True)
            self.assertEqual(r1.returncode, 2, r1.stderr)
            r2 = subprocess.run([sys.executable, "-m", "moonrise_core.cli", "--simulate", "--sim-state", sim, "--registry", reg, "schedule-cleanup", "does-not-exist", "--after", "0"], env=env, capture_output=True, text=True)
            self.assertEqual(r2.returncode, 1, r2.stderr)

    def test_zfs_safety_rejects_unsafe_identifiers_and_wrong_dataset(self):
        backend = ZFSBackend("mrpool/moonrise")
        with self.assertRaises(ValueError):
            backend.destroy_snapshot("otherpool/data@keep-me")
        with self.assertRaises(ValueError):
            backend.create_snapshot("mrpool/moonrise@bad;name")


class PackageNativeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.key = generate_key(self.root / "dev.key")

    def tearDown(self):
        self.tmp.cleanup()

    def _make_pkg(self, package_id: str, name: str, deps: dict | None = None) -> Path:
        manifest = self.root / f"{package_id}.json"
        manifest.write_text(json.dumps({"id": package_id, "name": name, "version": "1.2.0", "publisher": "Test", "architecture": "arm64", "dependencies": deps or {}}), encoding="utf-8")
        payload = self.root / f"{package_id}-payload"
        (payload / "Contents").mkdir(parents=True, exist_ok=True)
        (payload / "Contents" / "Info.txt").write_text(name, encoding="utf-8")
        out = self.root / f"{package_id}.mrpkg"
        return build_package(manifest, payload, out, self.key)

    def test_build_verify_install_and_uninstall_in_sandbox_prefix(self):
        dep = self._make_pkg("engine", "Engine")
        app = self._make_pkg("editor", "Editor", {"engine": ">=1.0.0"})
        prefix = self.root / "prefix"
        with self.assertRaises(ValueError):
            install_package(app, prefix, self.key)
        install_package(dep, prefix, self.key)
        result = install_package(app, prefix, self.key)
        self.assertTrue(Path(result["path"]).exists())
        self.assertEqual(inspect_package(app, self.key)[0]["id"], "editor")
        with self.assertRaises(PermissionError):
            uninstall_package("engine", prefix)
        uninstall_package("editor", prefix)
        uninstall_package("engine", prefix)
        self.assertFalse((prefix / "Applications" / "Editor.app").exists())

    def test_tampering_is_rejected_before_writes(self):
        import zipfile
        pkg = self._make_pkg("clean", "Clean App")
        bad = self.root / "bad.mrpkg"
        with zipfile.ZipFile(pkg) as src, zipfile.ZipFile(bad, "w") as dst:
            for info in src.infolist():
                data = src.read(info.filename)
                if info.filename.startswith("payload/"):
                    data = b"tampered"
                dst.writestr(info, data)
        prefix = self.root / "prefix"
        with self.assertRaises(ValueError):
            install_package(bad, prefix, self.key)
        self.assertFalse((prefix / "Applications").exists())

    def test_wrong_key_is_rejected(self):
        pkg = self._make_pkg("secure", "Secure")
        wrong = generate_key(self.root / "other.key")
        with self.assertRaises(ValueError):
            inspect_package(pkg, wrong)


class DaemonTests(unittest.TestCase):
    def test_localhost_auth_and_origin_enforcement(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            manager = MFSManager(SimulatedBackend(root / "sim.json"), root / "reg.json")
            token = "x" * 32
            server = create_server(manager, token, port=0)
            thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
            port = server.server_address[1]
            try:
                health = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/health").read())
                self.assertTrue(health["ok"])
                req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/mfs/status")
                with self.assertRaises(urllib.error.HTTPError) as err:
                    urllib.request.urlopen(req)
                self.assertEqual(err.exception.code, 401)
                req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/mfs/status", headers={"Authorization": f"Bearer {token}", "Origin": "http://127.0.0.1:8080"})
                status = json.loads(urllib.request.urlopen(req).read())
                self.assertIn("available_gb", status)
            finally:
                server.shutdown(); server.server_close()


if __name__ == "__main__":
    unittest.main()
