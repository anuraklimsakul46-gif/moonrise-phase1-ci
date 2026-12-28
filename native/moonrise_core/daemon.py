"""Authenticated localhost JSON bridge for the Moonrise desktop shell.

Runs on 127.0.0.1 only. Mutating operations require an explicit bearer token. It never
accepts shell strings, package prefixes or arbitrary filesystem paths from requests.
Destructive HTTP compact stays dry-run unless MFS_DAEMON_ALLOW_COMPACT=YES is explicitly set.
"""
from __future__ import annotations

import grp
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import os
from pathlib import Path
import pwd
import shutil
import signal
import subprocess
import threading

from .mfs import MFSManager, ZFSBackend

ALLOWED_TERMINAL_COMMANDS = {
    "ls", "cat", "pwd", "whoami", "uname", "freebsd-version", "date", "hostname",
    "df", "du", "uptime", "vmstat", "ps", "id",
}
ALLOWED_SUBCOMMANDS = {
    "zpool": {"list", "status", "iostat"},
    "zfs": {"list", "get", "status"},
    "pkg": {"info", "version", "stats"},
}
MAX_STREAM_BYTES = 65536


def _validate_argv(argv: object) -> list[str]:
    if not isinstance(argv, list) or not (1 <= len(argv) <= 16):
        raise ValueError("argv must be a list of 1-16 strings.")
    for item in argv:
        if not isinstance(item, str) or not (1 <= len(item) <= 256) or any(ord(c) < 32 or ord(c) == 127 for c in item):
            raise ValueError("argv contains an invalid argument.")
    exe = argv[0]
    if exe != os.path.basename(exe):
        raise PermissionError("Only bare command names from the allowlist are accepted (no paths).")
    if exe in ALLOWED_TERMINAL_COMMANDS:
        pass
    elif exe in ALLOWED_SUBCOMMANDS:
        if len(argv) < 2 or argv[1] not in ALLOWED_SUBCOMMANDS[exe]:
            raise PermissionError(f"{exe} only allows subcommands: {sorted(ALLOWED_SUBCOMMANDS[exe])}")
    else:
        raise PermissionError(f"Command '{exe}' is not in the terminal allowlist.")
    if exe == "sysctl" and any("=" in arg or arg == "-w" for arg in argv[1:]):
        raise PermissionError("sysctl write operations are not allowed.")
    return argv


def run_allowlisted_command(argv: object, username: str | None, timeout: float = 20) -> dict:
    if not username:
        raise PermissionError("Local terminal bridge is disabled on this host.")
    clean = _validate_argv(argv)
    pw = pwd.getpwnam(username)
    exe_path = shutil.which(clean[0])
    if not exe_path:
        raise ValueError(f"Command binary not found on this system: {clean[0]}")
    full_argv = [exe_path] + clean[1:]
    popen_kwargs: dict = {}
    if pw.pw_uid != os.geteuid():
        if os.geteuid() != 0:
            raise PermissionError("Switching terminal bridge user requires daemon to run as root.")
        extra_groups = [g.gr_gid for g in grp.getgrall() if username in g.gr_mem]
        popen_kwargs = {"user": pw.pw_uid, "group": pw.pw_gid, "extra_groups": extra_groups}
    cwd = pw.pw_dir if os.path.isdir(pw.pw_dir) else "/"
    proc = subprocess.Popen(
        full_argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        cwd=cwd, start_new_session=True, **popen_kwargs,
    )
    timed_out = False
    try:
        out_b, err_b = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        out_b, err_b = proc.communicate()
    truncated = len(out_b) > MAX_STREAM_BYTES or len(err_b) > MAX_STREAM_BYTES
    out = out_b[:MAX_STREAM_BYTES].decode("utf-8", errors="replace")
    err = err_b[:MAX_STREAM_BYTES].decode("utf-8", errors="replace")
    rc = proc.returncode if not timed_out else 124
    if timed_out:
        err += f"\n[moonrise-bridge] command timed out after {timeout}s and was terminated."
    return {"exitCode": rc, "stdout": out, "stderr": err, "user": username, "truncated": truncated}


class MoonriseHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler_cls, background_interval_sec: float = 0.0, manager: MFSManager | None = None):
        self.maintenance_stop = threading.Event()
        self.maintenance_thread: threading.Thread | None = None
        super().__init__(address, handler_cls)
        if background_interval_sec > 0 and manager is not None:
            def loop() -> None:
                while not self.maintenance_stop.wait(background_interval_sec):
                    try:
                        manager.run_maintenance(apply=True, force_now=False)
                    except Exception as exc:  # never crash the daemon thread
                        print(f"[moonrise-daemon] background maintenance warning: {exc}", flush=True)
            self.maintenance_thread = threading.Thread(target=loop, name="mfs-maintenance", daemon=True)
            self.maintenance_thread.start()

    def server_close(self) -> None:
        self.maintenance_stop.set()
        if self.maintenance_thread is not None and self.maintenance_thread.is_alive():
            self.maintenance_thread.join(timeout=5)
        super().server_close()


def create_server(manager: MFSManager, token: str, host: str = "127.0.0.1", port: int = 8765,
                  background_interval_sec: float = 0.0, terminal_user: str | None = None) -> ThreadingHTTPServer:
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
            self.end_headers()
            self.wfile.write(body)

        def _guard(self) -> bool:
            if not self._origin_ok() or not self._auth_ok():
                self._send(401, {"error": "unauthorized"})
                return False
            return True

        def do_OPTIONS(self) -> None:
            if not self._origin_ok():
                self._send(403, {"error": "origin not allowed"}); return
            self.send_response(204)
            if self.headers.get("Origin"):
                self.send_header("Access-Control-Allow-Origin", self.headers["Origin"])
            self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.end_headers()

        def do_GET(self) -> None:
            if self.path == "/v1/health":
                mode = "native-zfs" if isinstance(manager.backend, ZFSBackend) else "simulation"
                self._send(200, {"ok": True, "product": "Moonrise", "version": "1.0.2", "mode": mode}); return
            if not self._guard():
                return
            try:
                if self.path == "/v1/mfs/status":
                    self._send(200, manager.status())
                elif self.path == "/v1/mfs/snapshots":
                    # Read-only listing: background maintenance is the only scheduled cleaner.
                    self._send(200, manager.list_snapshots(run_maintenance=False))
                elif self.path == "/v1/mfs/verify":
                    self._send(200, manager.verify())
                elif self.path == "/v1/mfs/events":
                    with manager.registry.locked() as reg:
                        self._send(200, list(reg.get("events", [])))
                else:
                    self._send(404, {"error": "not found"})
            except PermissionError as exc:
                self._send(403, {"error": str(exc)})
            except Exception as exc:
                self._send(500, {"error": str(exc)})

        def do_POST(self) -> None:
            if not self._guard():
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length < 0 or length > 65536:
                    self._send(413, {"error": "body too large"}); return
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    self._send(400, {"error": "JSON body must be an object"}); return

                if self.path == "/v1/mfs/compact":
                    # Destructive execution remains disabled through the HTTP bridge by default.
                    allow = os.environ.get("MFS_DAEMON_ALLOW_COMPACT") == "YES"
                    apply = bool(body.get("apply", False)) and allow
                    result = manager.compact(pending_only=bool(body.get("pending_only", True)), dry_run=not apply, force_now=bool(body.get("now", False)))
                    self._send(200, result)
                elif self.path == "/v1/mfs/snapshots":
                    label = body.get("label")
                    if not isinstance(label, str) or not label.strip():
                        raise ValueError("label is required")
                    kind = body.get("kind", "manual")
                    if not isinstance(kind, str) or not kind or len(kind) > 32:
                        raise ValueError("kind must be a short string")
                    cleanup_after = body.get("cleanup_after")
                    if cleanup_after is not None and (isinstance(cleanup_after, bool) or not isinstance(cleanup_after, int) or cleanup_after < 0):
                        raise ValueError("cleanup_after must be a non-negative integer or null")
                    pinned = body.get("pinned", False)
                    if not isinstance(pinned, bool):
                        raise ValueError("pinned must be a boolean")
                    result = manager.create_snapshot(label.strip(), kind, cleanup_after=cleanup_after, pinned=pinned)
                    self._send(200, result)
                elif self.path == "/v1/mfs/schedule-cleanup":
                    snap_id = body.get("id")
                    if not isinstance(snap_id, str) or not snap_id:
                        raise ValueError("id is required")
                    after = body.get("after", 0)
                    if isinstance(after, bool) or not isinstance(after, int) or after < 0:
                        raise ValueError("after must be a non-negative integer")
                    self._send(200, manager.schedule_cleanup(snap_id, after))
                elif self.path == "/v1/terminal/exec":
                    effective_user = terminal_user if terminal_user is not None else os.environ.get("MOONRISE_TERMINAL_USER")
                    self._send(200, run_allowlisted_command(body.get("argv"), effective_user))
                else:
                    self._send(404, {"error": "not found"})
            except PermissionError as exc:
                self._send(403, {"error": str(exc)})
            except KeyError as exc:
                self._send(404, {"error": str(exc)})
            except (ValueError, RuntimeError, TypeError) as exc:
                self._send(400, {"error": str(exc)})
            except Exception as exc:
                self._send(500, {"error": str(exc)})

    return MoonriseHTTPServer((host, port), Handler, background_interval_sec=background_interval_sec, manager=manager)


def main() -> None:
    from .cli import _manager
    token = os.environ.get("MFS_DAEMON_TOKEN", "")
    path = os.environ.get("MFS_DAEMON_TOKEN_FILE")
    if path and Path(path).exists():
        token = Path(path).read_text(encoding="utf-8").strip()
    manager = _manager(type("Args", (), {
        "simulate": os.environ.get("MFS_SIMULATE") == "1",
        "sim_state": os.environ.get("MFS_SIM_STATE"),
        "registry": os.environ.get("MFS_REGISTRY"),
        "dataset": os.environ.get("MFS_DATASET", "zroot/moonrise"),
    })())
    interval = float(os.environ.get("MFS_DAEMON_MAINTENANCE_INTERVAL", "10"))
    server = create_server(manager, token, background_interval_sec=interval)
    signal.signal(signal.SIGTERM, lambda _s, _f: threading.Thread(target=server.shutdown, daemon=True).start())
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
