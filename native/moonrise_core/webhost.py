"""Local-only static server for the Moonrise VM desktop shell.

Binds 127.0.0.1:8080 only. Serves the prebuilt single-file Moonrise HTML and injects
runtime daemon connection settings (mode=native-zfs + bearer token) via a localhost
JSON endpoint protected against cross-site browser reads. Token is never baked into
the HTML file itself.
"""
from __future__ import annotations

from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import signal
import threading

ROOT_DIR = os.environ.get("MOONRISE_WEB_ROOT", "/usr/local/www/moonrise")
TOKEN_FILE = os.environ.get("MFS_DAEMON_TOKEN_FILE", "/usr/local/etc/moonrise/daemon.token")
DAEMON_URL = os.environ.get("MFS_DAEMON_URL", "http://127.0.0.1:8765")
DATASET = os.environ.get("MFS_DATASET", "zroot/moonrise")


class LocalWebHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=ROOT_DIR, **kwargs)

    def log_message(self, fmt: str, *args) -> None:
        # Never log query strings (config is fetched by fixed path, no token in URL).
        path = self.path.split("?", 1)[0]
        print(f"[moonrise-web] {self.client_address[0]} {self.command} {path}", flush=True)

    def end_headers(self) -> None:
        origin = self.headers.get("Origin")
        if origin in ("http://127.0.0.1:8080", "http://localhost:8080"):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        super().end_headers()

    def do_GET(self) -> None:
        clean = self.path.split("?", 1)[0]
        if clean == "/moonrise-vm-config.json":
            # Refuse cross-site browser fetches so another website open on this machine
            # cannot read the local daemon bearer token.
            fetch_site = self.headers.get("Sec-Fetch-Site")
            origin = self.headers.get("Origin")
            if fetch_site == "cross-site" or (origin and origin not in ("http://127.0.0.1:8080", "http://localhost:8080")):
                self._send_json(403, {"error": "cross-site config read refused"})
                return
            try:
                token = Path(TOKEN_FILE).read_text(encoding="utf-8").strip()
            except OSError:
                self._send_json(503, {"error": "daemon token not initialized"}); return
            self._send_json(200, {
                "mode": "native-zfs", "daemonUrl": DAEMON_URL, "token": token,
                "dataset": DATASET, "version": "1.0.2", "build": "24B61", "productLabel": "Moonrise 1.0.2",
            })
            return
        super().do_GET()

    def _send_json(self, code: int, data: dict) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)


class LocalWebServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main() -> None:
    server = LocalWebServer(("127.0.0.1", 8080), LocalWebHandler)
    signal.signal(signal.SIGTERM, lambda _s, _f: threading.Thread(target=server.shutdown, daemon=True).start())
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
