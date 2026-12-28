#!/usr/bin/env python3
"""Build-host serial bridge for QEMU TCP serial socket (Linux build host only).

Connects to QEMU's TCP serial server, appends all serial RX bytes to a log file, and
listens on a separate localhost TCP control port. Bytes sent to the control port are
forwarded verbatim to the guest serial port. Standard library only.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import selectors
import socket
import sys
import time


def main() -> int:
    if sys.platform == "darwin":
        print("Refusing: serial_bridge.py is for remote Linux build hosts only.", file=sys.stderr)
        return 2
    ap = argparse.ArgumentParser()
    ap.add_argument("--serial-port", type=int, default=4444)
    ap.add_argument("--control-port", type=int, default=4445)
    ap.add_argument("--log", required=True)
    args = ap.parse_args()

    log_path = Path(args.log)
    log_path.parent.mkdir(parents=True, exist_ok=True)

    # Wait for QEMU's serial server to listen.
    serial = None
    for _ in range(100):
        try:
            serial = socket.create_connection(("127.0.0.1", args.serial_port), timeout=2)
            break
        except OSError:
            time.sleep(0.2)
    if serial is None:
        print("Could not connect to QEMU serial port", file=sys.stderr)
        return 1
    serial.setblocking(False)

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", args.control_port))
    srv.listen(16)
    srv.setblocking(False)

    sel = selectors.DefaultSelector()
    sel.register(serial, selectors.EVENT_READ, "serial")
    sel.register(srv, selectors.EVENT_READ, "srv")
    clients: set[socket.socket] = set()

    with log_path.open("ab", buffering=0) as logf:
        while True:
            for key, _ in sel.select(timeout=1.0):
                if key.data == "serial":
                    try:
                        data = serial.recv(65536)
                    except OSError:
                        return 0
                    if not data:
                        return 0
                    logf.write(data)
                    # Echo serial output to attached control clients as well.
                    dead = []
                    for c in list(clients):
                        try:
                            c.sendall(data)
                        except OSError:
                            dead.append(c)
                    for c in dead:
                        try:
                            sel.unregister(c)
                        except Exception:
                            pass
                        clients.discard(c)
                        c.close()
                elif key.data == "srv":
                    c, _ = srv.accept()
                    c.setblocking(False)
                    clients.add(c)
                    try:
                        sel.register(c, selectors.EVENT_READ, "client")
                    except Exception:
                        pass
                else:
                    c: socket.socket = key.fileobj
                    try:
                        data = c.recv(65536)
                    except OSError:
                        data = b""
                    if not data:
                        try:
                            sel.unregister(c)
                        except Exception:
                            pass
                        clients.discard(c)
                        c.close()
                    else:
                        serial.setblocking(True)
                        try:
                            serial.sendall(data)
                        finally:
                            serial.setblocking(False)


if __name__ == "__main__":
    raise SystemExit(main())
