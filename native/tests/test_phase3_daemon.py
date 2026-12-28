from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import pwd
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from moonrise_core.daemon import create_server
from moonrise_core.mfs import MFSManager, SimulatedBackend
from moonrise_core import webhost

ORIGIN = "http://127.0.0.1:8080"


def http_call(port: int, method: str, path: str, body: dict | None = None, token: str | None = None,
              origin: str | None = ORIGIN, extra_headers: dict | None = None) -> tuple[int, dict]:
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if origin is not None:
        headers["Origin"] = origin
    if extra_headers:
        headers.update(extra_headers)
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    payload = json.dumps(body) if body is not None else None
    conn.request(method, path, body=payload, headers=headers)
    resp = conn.getresponse()
    raw = resp.read()
    code = resp.status
    conn.close()
    return code, json.loads(raw.decode("utf-8")) if raw else {}


class Phase3DaemonTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.backend = SimulatedBackend(self.root / "sim.json")
        self.manager = MFSManager(self.backend, self.root / "reg.json", "zroot/moonrise")
        self.token = "t" * 48
        self.servers = []

    def tearDown(self):
        for server in self.servers:
            server.shutdown()
            server.server_close()
        self.td.cleanup()

    def start_server(self, **kwargs):
        server = create_server(self.manager, self.token, port=0, **kwargs)
        self.servers.append(server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server.server_address[1]

    def test_auth_origin_and_null_origin_rejected(self):
        port = self.start_server()
        self.assertEqual(http_call(port, "GET", "/v1/mfs/status")[0], 401)
        self.assertEqual(http_call(port, "GET", "/v1/mfs/status", token=self.token, origin="http://evil.example")[0], 401)
        self.assertEqual(http_call(port, "GET", "/v1/mfs/status", token=self.token, origin="null")[0], 401)
        self.assertEqual(http_call(port, "GET", "/v1/mfs/status", token="wrong-token-1234567890abcdef")[0], 401)
        code, body = http_call(port, "GET", "/v1/mfs/status", token=self.token)
        self.assertEqual(code, 200)
        self.assertIn("available_gb", body)
        self.assertEqual(http_call(port, "OPTIONS", "/v1/mfs/status", origin="http://evil.example")[0], 403)

    def test_snapshot_endpoints_policies_and_read_only_get(self):
        port = self.start_server()
        # Create a snapshot already due for cleanup; read-only GET must NOT delete it.
        code, snap = http_call(port, "POST", "/v1/mfs/snapshots", {"label": "Due soon", "cleanup_after": 0}, self.token)
        self.assertEqual(code, 200)
        zname = snap["zfs_name"]
        self.assertEqual(snap["status"], "Pending Cleanup")
        code, listed = http_call(port, "GET", "/v1/mfs/snapshots", token=self.token)
        self.assertEqual(code, 200)
        self.assertTrue(any(s["zfs_name"] == zname for s in listed), "GET snapshots must not run maintenance deletion")

        # Pinned creation + invalid pinned schedule rejected with 400
        code, pinned = http_call(port, "POST", "/v1/mfs/snapshots", {"label": "Keep me", "pinned": True}, self.token)
        self.assertEqual(code, 200)
        self.assertEqual(http_call(port, "POST", "/v1/mfs/snapshots", {"label": "Bad", "pinned": True, "cleanup_after": 5}, self.token)[0], 400)
        self.assertEqual(http_call(port, "POST", "/v1/mfs/schedule-cleanup", {"id": pinned["zfs_name"], "after": 0}, self.token)[0], 403)
        self.assertEqual(http_call(port, "POST", "/v1/mfs/schedule-cleanup", {"id": zname, "after": -1}, self.token)[0], 400)
        self.assertEqual(http_call(port, "POST", "/v1/mfs/snapshots", {"label": ""}, self.token)[0], 400)

        # HTTP compact --apply cannot delete when MFS_DAEMON_ALLOW_COMPACT is not YES.
        with patch.dict(os.environ, {"MFS_DAEMON_ALLOW_COMPACT": "NO"}):
            code, compact = http_call(port, "POST", "/v1/mfs/compact", {"pending_only": True, "apply": True, "now": True}, self.token)
        self.assertEqual(code, 200)
        self.assertFalse(compact["applied"])
        self.assertTrue(any(s["zfs_name"] == zname for s in self.backend.list_snapshots()))

        # Non-pinned schedule works even when a same-second sibling has the "-2" suffix
        code, sched = http_call(port, "POST", "/v1/mfs/schedule-cleanup", {"id": zname, "after": 60}, self.token)
        self.assertEqual(code, 200, sched)
        self.assertEqual(sched["status"], "Pending Cleanup")

    def test_background_maintenance_cleans_due_only_without_ui_requests(self):
        port = self.start_server(background_interval_sec=0.1)
        _, due = http_call(port, "POST", "/v1/mfs/snapshots", {"label": "AutoClean", "cleanup_after": 0}, self.token)
        _, pinned = http_call(port, "POST", "/v1/mfs/snapshots", {"label": "PinnedKeep", "pinned": True}, self.token)
        # Deliberately make NO further HTTP requests; maintenance thread must clean on its own.
        deadline = time.time() + 5
        names = []
        while time.time() < deadline:
            names = [s["zfs_name"] for s in self.backend.list_snapshots()]
            if due["zfs_name"] not in names:
                break
            time.sleep(0.1)
        self.assertNotIn(due["zfs_name"], names)
        self.assertIn(pinned["zfs_name"], names)
        # Force thread cleanup check via tearDown (server_close must join cleanly).

    def test_local_terminal_bridge_allowlist_and_user_gating(self):
        port = self.start_server()
        env_clean = {k: v for k, v in os.environ.items() if k != "MOONRISE_TERMINAL_USER"}
        with patch.dict(os.environ, env_clean, clear=True):
            self.assertEqual(http_call(port, "POST", "/v1/terminal/exec", {"argv": ["pwd"]}, self.token)[0], 403)

        me = pwd.getpwuid(os.geteuid()).pw_name
        with patch.dict(os.environ, {"MOONRISE_TERMINAL_USER": me}):
            code, res = http_call(port, "POST", "/v1/terminal/exec", {"argv": ["pwd"]}, self.token)
            self.assertEqual(code, 200)
            self.assertEqual(res["exitCode"], 0)
            self.assertEqual(res["user"], me)
            self.assertEqual(http_call(port, "POST", "/v1/terminal/exec", {"argv": ["sh", "-c", "id"]}, self.token)[0], 403)
            self.assertEqual(http_call(port, "POST", "/v1/terminal/exec", {"argv": ["zfs", "destroy", "pool@x"]}, self.token)[0], 403)
            self.assertEqual(http_call(port, "POST", "/v1/terminal/exec", {"argv": ["/bin/ls"]}, self.token)[0], 403)
            self.assertEqual(http_call(port, "POST", "/v1/terminal/exec", {"argv": ["sysctl", "kern.ostype=bad"]}, self.token)[0], 403)


class WebhostTests(unittest.TestCase):
    def test_vm_config_injection_and_cross_site_protection(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "index.html").write_text("<html>Moonrise VM</html>", encoding="utf-8")
            token_file = root / "daemon.token"
            token_file.write_text("k" * 64, encoding="utf-8")
            with patch.object(webhost, "ROOT_DIR", str(root)), patch.object(webhost, "TOKEN_FILE", str(token_file)):
                server = webhost.LocalWebServer(("127.0.0.1", 0), webhost.LocalWebHandler)
                threading.Thread(target=server.serve_forever, daemon=True).start()
                port = server.server_address[1]
                try:
                    code, _ = http_call(port, "GET", "/moonrise-vm-config.json", origin="http://evil.example")
                    self.assertEqual(code, 403)
                    code, _ = http_call(port, "GET", "/moonrise-vm-config.json", origin=None, extra_headers={"Sec-Fetch-Site": "cross-site"})
                    self.assertEqual(code, 403)
                    code, cfg = http_call(port, "GET", "/moonrise-vm-config.json")
                    self.assertEqual(code, 200)
                    self.assertEqual(cfg["mode"], "native-zfs")
                    self.assertEqual(cfg["token"], "k" * 64)
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    conn.request("GET", "/")
                    resp = conn.getresponse()
                    self.assertEqual(resp.status, 200)
                    self.assertIn(b"Moonrise VM", resp.read())
                    conn.close()
                finally:
                    server.shutdown()
                    server.server_close()


if __name__ == "__main__":
    unittest.main()
