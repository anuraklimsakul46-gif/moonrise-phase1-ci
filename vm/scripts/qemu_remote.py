#!/usr/bin/env python3
"""Remote Linux build-host QEMU controller for Moonrise FreeBSD guests.

Refuses to run on macOS. Only operates on files/ports explicitly under a build workdir.
Standard library only (runs with Python 3 on Ubuntu Linux).
"""
from __future__ import annotations

import argparse
import base64
import json
import os
from pathlib import Path
import re
import socket
import struct
import subprocess
import sys
import time
import zlib


def refuse_macos() -> None:
    if sys.platform == "darwin":
        print("Refusing: qemu_remote.py must only run on a remote Linux build host, never on macOS.", file=sys.stderr)
        raise SystemExit(2)


def ppm_to_png(ppm_path: Path, png_path: Path) -> None:
    data = Path(ppm_path).read_bytes()
    # Parse binary P6 PPM header (allow comments).
    pos = 0
    tokens: list[bytes] = []
    while len(tokens) < 4:
        while pos < len(data) and data[pos] in b" \t\r\n":
            pos += 1
        if pos < len(data) and data[pos] == ord("#"):
            while pos < len(data) and data[pos] not in b"\r\n":
                pos += 1
            continue
        start = pos
        while pos < len(data) and data[pos] not in b" \t\r\n":
            pos += 1
        tokens.append(data[start:pos])
    pos += 1  # single whitespace after maxval
    magic, w_b, h_b, maxv_b = tokens
    if magic != b"P6" or int(maxv_b) != 255:
        raise ValueError(f"Unsupported PPM header: {tokens}")
    w, h = int(w_b), int(h_b)
    raw = data[pos:pos + w * h * 3]
    stride = w * 3
    scanlines = b"".join(b"\x00" + raw[y * stride:(y + 1) * stride] for y in range(h))

    def chunk(tag: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)

    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(scanlines, 6)) + chunk(b"IEND", b"")
    png_path.write_bytes(png)


class SerialClient:
    def __init__(self, control_port: int, initial_log: Path | None = None):
        self.sock = socket.create_connection(("127.0.0.1", control_port), timeout=15)
        self.sock.setblocking(False)
        self.buf = b""
        if initial_log and Path(initial_log).exists():
            raw = Path(initial_log).read_bytes()[-65536:]
            self.buf += raw

    def close(self) -> None:
        self.sock.close()

    def send(self, text: str) -> None:
        self.sock.sendall(text.encode("utf-8"))

    def _pump(self, timeout: float) -> None:
        self.sock.setblocking(True)
        self.sock.settimeout(timeout)
        try:
            chunk = self.sock.recv(65536)
            if chunk:
                self.buf += chunk
        except socket.timeout:
            pass
        finally:
            self.sock.setblocking(False)

    def read_until(self, pattern: str, timeout: float) -> str:
        rx = re.compile(pattern.encode("utf-8"))
        deadline = time.time() + timeout
        pos = 0
        while time.time() < deadline:
            m = rx.search(self.buf, pos)
            if m:
                end = m.end()
                out = self.buf[:end].decode("utf-8", errors="replace")
                self.buf = self.buf[end:]
                return out
            pos = max(0, len(self.buf) - 512)
            self._pump(min(2.0, max(0.05, deadline - time.time())))
        tail = self.buf[-3000:].decode("utf-8", errors="replace")
        raise TimeoutError(f"Timed out waiting for {pattern!r}. Serial tail:\n{tail}")

    def run_cmd(self, cmd: str, timeout: float = 600) -> tuple[int, str]:
        marker = f"MRRC{int(time.time() * 1000) % 1000000}"
        # Echoed command contains literal $? so only command output matches digits.
        self.send(cmd + f"; echo {marker}_$?\n")
        out = self.read_until(rf"{marker}_(\d+)", timeout=timeout)
        m = re.search(rf"{marker}_(\d+)", out)
        rc = int(m.group(1)) if m else -1
        return rc, out


def find_firmware() -> str:
    candidates = [
        "/usr/share/qemu-efi-aarch64/QEMU_EFI.fd",
        "/usr/share/AAVMF/AAVMF_CODE.fd",
        "/usr/share/qemu/edk2-aarch64-code.fd",
    ]
    for c in candidates:
        if Path(c).is_file():
            return c
    raise FileNotFoundError("No aarch64 UEFI firmware found; set QEMU_UEFI env var.")


def cmd_start(args: argparse.Namespace) -> None:
    refuse_macos()
    img = Path(args.image)
    if not img.is_absolute() or not img.is_file():
        raise SystemExit(f"Image must be an existing absolute file path: {img}")
    run_dir = Path(args.run_dir).resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    log_path = run_dir / "serial.log"
    qemu_log = open(run_dir / "qemu-stderr.log", "ab")
    uefi = args.firmware or os.environ.get("QEMU_UEFI") or find_firmware()

    qemu_cmd = [
        args.qemu_bin,
        "-M", "virt",
        "-accel", "tcg,thread=multi",
        "-cpu", args.cpu,
        "-smp", str(args.smp),
        "-m", str(args.ram_mb),
        "-bios", uefi,
        "-drive", f"if=none,file={img},format=qcow2,id=hd0,cache=writeback",
        "-device", "virtio-blk-device,drive=hd0",
        "-device", "virtio-net-device,netdev=net0",
        "-netdev", f"user,id=net0,hostfwd=tcp:127.0.0.1:{args.ssh_port}-:22",
        "-device", "virtio-gpu-pci",
        "-display", "none",
        "-vnc", f"127.0.0.1:{args.vnc_display}",
        "-qmp", f"unix:{run_dir}/qmp.sock,server=on,wait=off",
        "-serial", f"tcp:127.0.0.1:{args.serial_port},server=on,wait=off",
    ]
    (run_dir / "qemu-command.json").write_text(json.dumps(qemu_cmd, indent=2), encoding="utf-8")
    t0 = time.time()
    proc = subprocess.Popen(qemu_cmd, stdout=qemu_log, stderr=subprocess.STDOUT, start_new_session=True, close_fds=True)
    (run_dir / "qemu.pid").write_text(str(proc.pid), encoding="utf-8")
    (run_dir / "boot-start-epoch").write_text(str(t0), encoding="utf-8")
    print(f"QEMU started pid={proc.pid}, boot clock started at {t0:.3f}")

    bridge_cmd = [
        sys.executable, str(Path(__file__).with_name("serial_bridge.py")),
        "--serial-port", str(args.serial_port),
        "--control-port", str(args.control_port),
        "--log", str(log_path),
    ]
    bproc = subprocess.Popen(bridge_cmd, stdout=open(run_dir / "serial-bridge.log", "ab"), stderr=subprocess.STDOUT, start_new_session=True)
    (run_dir / "bridge.pid").write_text(str(bproc.pid), encoding="utf-8")
    print(f"Serial bridge started pid={bproc.pid}")

    time.sleep(4)
    if proc.poll() is not None:
        qerr = (run_dir / "qemu-stderr.log").read_text(errors="replace")
        print("QEMU exited immediately with code", proc.returncode, "\nSTDERR:\n", qerr, file=sys.stderr)
        raise SystemExit(f"QEMU exited immediately (rc={proc.returncode}): {qerr}")
    if bproc.poll() is not None:
        berr = (run_dir / "serial-bridge.log").read_text(errors="replace")
        qerr = (run_dir / "qemu-stderr.log").read_text(errors="replace")
        raise SystemExit(f"Serial bridge exited immediately: {berr}\nQEMU stderr:\n{qerr}")
    print("QEMU and serial bridge both alive after 4s check.")


def cmd_bootstrap(args: argparse.Namespace) -> None:
    refuse_macos()
    run_dir = Path(args.run_dir).resolve()
    pub_key = Path(args.pubkey).read_text(encoding="utf-8").strip()
    t0 = float((run_dir / "boot-start-epoch").read_text().strip())
    deadline = time.time() + args.timeout
    client = None
    while time.time() < deadline:
        try:
            client = SerialClient(args.control_port)
            client.read_until(r"login:\s*$", timeout=min(90, max(5, deadline - time.time())))
            break
        except (TimeoutError, OSError) as exc:
            # Fail fast if QEMU or bridge has died.
            for pf in ("qemu.pid", "bridge.pid"):
                pfile = run_dir / pf
                if pfile.exists():
                    try:
                        os.kill(int(pfile.read_text().strip()), 0)
                    except ProcessLookupError:
                        qerr = (run_dir / "qemu-stderr.log").read_text(errors="replace") if (run_dir / "qemu-stderr.log").exists() else ""
                        berr = (run_dir / "serial-bridge.log").read_text(errors="replace") if (run_dir / "serial-bridge.log").exists() else ""
                        stail = (run_dir / "serial.log").read_text(errors="replace")[-3000:] if (run_dir / "serial.log").exists() else ""
                        raise SystemExit(f"{pf} process is dead.\nQEMU stderr:\n{qerr}\nBridge stderr:\n{berr}\nSerial tail:\n{stail}")
            print(f"Waiting for guest login prompt... ({type(exc).__name__})", flush=True)
            if client:
                client.close()
            client = None
            time.sleep(5)
    if client is None:
        raise SystemExit("Guest did not reach login prompt in time.")

    boot_seconds = time.time() - t0
    (run_dir / "boot-to-login-seconds").write_text(f"{boot_seconds:.3f}\n", encoding="utf-8")
    print(f"Guest reached login prompt after {boot_seconds:.1f}s (TCG)")

    # Try root first, fall back to freebsd + su if needed.
    logged_in_root = False
    for user, pw in (("root", "root"), ("freebsd", "freebsd")):
        client.send(f"{user}\n")
        client.read_until(r"Password:", timeout=30)
        client.send(pw + "\n")
        try:
            out = client.read_until(r"(?:#|\$)\s*$", timeout=30)
            if "Login incorrect" in out:
                continue
            # Set deterministic prompt and disable tty echo so command output parsing is clean.
            client.send("export PS1='MRSH# '\n")
            client.read_until(r"MRSH#\s*$", timeout=10)
            client.send("stty -echo\n")
            client.read_until(r"MRSH#\s*$", timeout=10)
            rc, who = client.run_cmd("id -u")
            if user == "root" and rc == 0:
                logged_in_root = True
                break
            if user == "freebsd":
                client.send("su -\n")
                try:
                    client.read_until(r"Password:", timeout=10)
                    client.send("root\n")
                    client.read_until(r"MRSH#\s*$", timeout=15)
                    client.send("export PS1='MRSH# ' && stty -echo\n")
                    client.read_until(r"MRSH#\s*$", timeout=10)
                    rc, who2 = client.run_cmd("id -u")
                    if rc == 0:
                        logged_in_root = True
                        break
                except TimeoutError:
                    continue
        except TimeoutError:
            continue

    if not logged_in_root:
        client.close()
        raise SystemExit("Could not obtain root shell via serial console.")

    print("Root shell established on serial console.")
    rc, info = client.run_cmd("uname -a; freebsd-version; zpool list; zfs list; df -h; ifconfig", timeout=120)
    (run_dir / "serial-preflight.txt").write_text(info, encoding="utf-8")
    print(info)

    # Ensure DHCP network is up.
    client.run_cmd("IFACE=$(ifconfig -l | tr ' ' '\\n' | grep -E '^(vtnet|em|igb|ue)' | head -1); [ -z \"$IFACE\" ] || (ifconfig \"$IFACE\" | grep -q 'inet ' || dhclient \"$IFACE\")", timeout=120)

    pub_b64 = base64.b64encode(pub_key.encode()).decode()
    setup_cmd = (
        "mkdir -p /root/.ssh && chmod 700 /root/.ssh && "
        f"echo {pub_b64} | base64 -d >> /root/.ssh/authorized_keys && "
        "sort -u /root/.ssh/authorized_keys -o /root/.ssh/authorized_keys && chmod 600 /root/.ssh/authorized_keys && "
        "(id freebsd >/dev/null 2>&1 && mkdir -p /home/freebsd/.ssh && chmod 700 /home/freebsd/.ssh && "
        f"echo {pub_b64} | base64 -d >> /home/freebsd/.ssh/authorized_keys && "
        "chown -R freebsd:freebsd /home/freebsd/.ssh && chmod 600 /home/freebsd/.ssh/authorized_keys || true) && "
        "sed -i '' 's/^[#[:space:]]*PermitRootLogin.*/PermitRootLogin prohibit-password/' /etc/ssh/sshd_config && "
        "(grep -q '^PermitRootLogin' /etc/ssh/sshd_config || echo 'PermitRootLogin prohibit-password' >> /etc/ssh/sshd_config) && "
        "sysrc sshd_enable=YES && service sshd restart"
    )
    rc, out = client.run_cmd(setup_cmd, timeout=120)
    print("sshd setup rc:", rc)
    print(out)
    client.close()
    if rc != 0:
        raise SystemExit(f"sshd setup failed with rc={rc}")

    # Verify SSH key connectivity from host.
    ssh_base = [
        "ssh", "-i", args.privkey, "-p", str(args.ssh_port),
        "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=no",
        "-o", f"UserKnownHostsFile={run_dir / 'known_hosts'}",
        "-o", "ConnectTimeout=10", "root@127.0.0.1",
    ]
    for attempt in range(20):
        r = subprocess.run(ssh_base + ["echo SSH_OK && uname -a"], capture_output=True, text=True, timeout=40)
        if r.returncode == 0 and "SSH_OK" in r.stdout:
            print("SSH key authentication verified:", r.stdout.strip())
            return
        time.sleep(5)
    raise SystemExit(f"SSH verification failed: {r.stderr}")


def cmd_qmp_screenshot(args: argparse.Namespace) -> None:
    refuse_macos()
    sock_path = args.qmp
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.connect(sock_path)
    s.settimeout(10)
    f = s.makefile("rb")

    def read_msg():
        return json.loads(f.readline().decode("utf-8"))

    read_msg()  # greeting
    s.sendall(b'{"execute":"qmp_capabilities"}\n')
    read_msg()
    ppm = args.ppm
    req = {"execute": "screendump", "arguments": {"filename": ppm}}
    s.sendall(json.dumps(req).encode() + b"\n")
    for _ in range(10):
        resp = read_msg()
        if resp.get("return") == {} or "error" in resp:
            break
    f.close(); s.close()
    ppm_to_png(Path(ppm), Path(args.png))
    print("Wrote screenshot:", args.png)


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start")
    s.add_argument("--image", required=True)
    s.add_argument("--run-dir", required=True)
    s.add_argument("--ram-mb", type=int, default=4096)
    s.add_argument("--smp", type=int, default=4)
    s.add_argument("--cpu", default="cortex-a72")
    s.add_argument("--ssh-port", type=int, default=10022)
    s.add_argument("--serial-port", type=int, default=4444)
    s.add_argument("--control-port", type=int, default=4445)
    s.add_argument("--vnc-display", type=int, default=5)
    s.add_argument("--qemu-bin", default="qemu-system-aarch64")
    s.add_argument("--firmware", default=None)
    s.set_defaults(func=cmd_start)

    b = sub.add_parser("bootstrap")
    b.add_argument("--run-dir", required=True)
    b.add_argument("--pubkey", required=True)
    b.add_argument("--privkey", required=True)
    b.add_argument("--ssh-port", type=int, default=10022)
    b.add_argument("--control-port", type=int, default=4445)
    b.add_argument("--timeout", type=int, default=1500)
    b.set_defaults(func=cmd_bootstrap)

    q = sub.add_parser("qmp-screenshot")
    q.add_argument("--qmp", required=True)
    q.add_argument("--ppm", required=True)
    q.add_argument("--png", required=True)
    q.set_defaults(func=cmd_qmp_screenshot)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
