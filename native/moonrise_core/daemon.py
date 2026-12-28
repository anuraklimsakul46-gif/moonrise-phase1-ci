"""Authenticated localhost JSON bridge for the Moonrise desktop shell.

Runs on 127.0.0.1 only. Mutating operations require an explicit bearer token. It never
accepts shell strings, package prefixes or arbitrary filesystem paths from requests.
"""
from __future__ import annotations

import hmac
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path

from .mfs import MFSManager


def create_server(manager: MFSManager, token: str, host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    if not token or len(token) < 24:
        raise ValueError("Daemon token must be at least 24 characters.")
    allowed_origins = {"http://127.0.0.1:8080", "http://localhost:8080", None}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:  # keep journal useful but free of tokens
            print(f"[moonrise-daemon] {self.address_string()} {fmt % args}", flush=True)

        def _origin_ok(self) -> bool:
            origin = self.headers.get("Origin")
            return origin in allowed_origins

        def _auth_ok(self) -> bool:
            value = self.headers.get("Authorization", "")
            return hmac.compare_digest(value, f"Bearer {token}")

        def _send(self, code: int, data) -> None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            origin = self.headers.get("Origin")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            if origin in allowed_origins and origin is not None:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
            self.send_header("Cache-Control", "no-store")
            self.end_headers(); self.wfile.write(body)

        def do_OPTIONS(self) -> None:
            if not self._origin_ok(): self._send(403, {"error": "origin not allowed"}); return
            self.send_response(204)
            if self.headers.get("Origin"): self.send_header("Access-Control-Allow-Origin", self.headers["Origin"])
            self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.end_headers()

        def do_GET(self) -> None:
            if self.path == "/v1/health": self._send(200, {"ok": True, "product": "Moonrise", "version": "1.0.2"}); return
            if not self._origin_ok() or not self._auth_ok(): self._send(401, {"error": "unauthorized"}); return
            try:
                if self.path == "/v1/mfs/status": self._send(200, manager.status())
                elif self.path == "/v1/mfs/snapshots": self._send(200, manager.list_snapshots())
                elif self.path == "/v1/mfs/verify": self._send(200, manager.verify())
                else: self._send(404, {"error": "not found"})
            except Exception as exc: self._send(500, {"error": str(exc)})

        def do_POST(self) -> None:
            if not self._origin_ok() or not self._auth_ok(): self._send(401, {"error": "unauthorized"}); return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length > 65536: self._send(413, {"error": "body too large"}); return
                body = json.loads(self.rfile.read(length) or b"{}")
                if self.path == "/v1/mfs/compact":
                    # Destructive execution remains disabled through the HTTP bridge by default.
                    # Set MFS_DAEMON_ALLOW_COMPACT=YES in the service environment only after VM review.
                    allow = os.environ.get("MFS_DAEMON_ALLOW_COMPACT") == "YES"
                    apply = bool(body.get("apply", False)) and allow
                    result = manager.compact(pending_only=bool(body.get("pending_only", True)), dry_run=not apply, force_now=bool(body.get("now", False)))
                    self._send(200, result)
                else: self._send(404, {"error": "not found"})
            except Exception as exc: self._send(400, {"error": str(exc)})

    return ThreadingHTTPServer((host, port), Handler)


def main() -> None:
    from .cli import _manager
    token = os.environ.get("MFS_DAEMON_TOKEN", "")
    path = os.environ.get("MFS_DAEMON_TOKEN_FILE")
    if path and Path(path).exists(): token = Path(path).read_text(encoding="utf-8").strip()
    manager = _manager(type("Args", (), {"simulate": os.environ.get("MFS_SIMULATE") == "1", "sim_state": os.environ.get("MFS_SIM_STATE"), "registry": os.environ.get("MFS_REGISTRY"), "dataset": os.environ.get("MFS_DATASET", "zroot/moonrise")})())
    server = create_server(manager, token)
    try: server.serve_forever()
    except KeyboardInterrupt: server.server_close()


if __name__ == "__main__":
    main()
