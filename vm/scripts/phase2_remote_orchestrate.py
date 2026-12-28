#!/usr/bin/env python3
"""Build-host orchestration for Phase 2 against a booted FreeBSD guest.

Runs ONLY on the remote Linux build host. Connects to the guest via forwarded localhost
SSH with a temporary key. Never executes guest commands on the host itself.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time


def refuse_macos() -> None:
    if sys.platform == "darwin":
        print("Refusing: phase2_remote_orchestrate.py runs on remote Linux build host only.", file=sys.stderr)
        raise SystemExit(2)


def main() -> int:
    refuse_macos()
    if len(sys.argv) < 4:
        print("Usage: phase2_remote_orchestrate.py <project_root> <run_dir> <out_dir> [ssh_port]", file=sys.stderr)
        return 2
    project = Path(sys.argv[1]).resolve()
    run_dir = Path(sys.argv[2]).resolve()
    out_dir = Path(sys.argv[3]).resolve()
    ssh_port = sys.argv[4] if len(sys.argv) > 4 else "10022"
    out_dir.mkdir(parents=True, exist_ok=True)

    key = str(run_dir / "id_ed25519")
    kh = str(run_dir / "known_hosts")
    ssh_base = [
        "ssh", "-i", key, "-p", ssh_port,
        "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=no",
        "-o", f"UserKnownHostsFile={kh}",
        "-o", "ConnectTimeout=15",
        "-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=20",
        "root@127.0.0.1",
    ]

    orch_log = out_dir / "orchestrator.log"
    summary_steps: list[dict] = []

    def log(msg: str) -> None:
        line = f"[{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}] {msg}"
        print(line, flush=True)
        with orch_log.open("a", encoding="utf-8") as f:
            f.write(line + "\n")

    def guest(label: str, remote_cmd: str, timeout: int = 1800, allow_fail: bool = False, stream: bool = False) -> int:
        log(f"=== GUEST STEP: {label} ===\n$ {remote_cmd}")
        t0 = time.time()
        full_log = out_dir / f"step-{len(summary_steps):02d}-{label}.log"
        with full_log.open("wb") as lf:
            import selectors
            proc = subprocess.Popen(ssh_base + [remote_cmd], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0)
            sel = selectors.DefaultSelector()
            assert proc.stdout is not None
            sel.register(proc.stdout, selectors.EVENT_READ)
            timed_out = False
            deadline = time.time() + timeout
            while True:
                remaining = deadline - time.time()
                if remaining <= 0:
                    timed_out = True
                    break
                for key, _ in sel.select(timeout=min(2.0, max(0.1, remaining))):
                    chunk = key.fileobj.read(65536)
                    if not chunk:
                        sel.unregister(key.fileobj)
                    else:
                        lf.write(chunk)
                        if stream:
                            sys.stdout.write(chunk.decode("utf-8", errors="replace"))
                            sys.stdout.flush()
                if not sel.get_map():
                    break
            rc = proc.wait(timeout=30) if not timed_out else -9
            if timed_out:
                proc.kill()
                rc = -9
        dt = round(time.time() - t0, 2)
        summary_steps.append({"label": label, "rc": rc, "duration_s": dt, "log_file": full_log.name, "command": remote_cmd})
        (out_dir / "steps.json").write_text(json.dumps(summary_steps, indent=2), encoding="utf-8")
        log(f"=== END STEP {label}: rc={rc}, duration={dt}s ===")
        if rc != 0 and not allow_fail:
            raise RuntimeError(f"Guest step '{label}' failed with rc={rc}; see {full_log}")
        return rc

    # 1. Guest baseline and network/pkg checks.
    guest("00-baseline-info", "uname -a; freebsd-version; zpool list; zfs list; ifconfig; df -h; date -u")
    guest("01-pkg-abi-and-search", "pkg config abi; cat /usr/local/etc/pkg/repos/FreeBSD.conf 2>/dev/null || true; pkg update -f", timeout=1800)
    guest("02-pkg-search-phase4-names", (
        "echo '--- exact names (-e) ---'; "
        "for p in python3 xorg-server xinit openbox chromium lightdm slim xfce4; do echo \"[$p]\"; pkg search -q -e \"$p\" || true; done; "
        "echo '--- chromium prefix ---'; pkg search -q '^chromium-1'; "
        "echo '--- lightweight shells (fvwm3/labwc/icewm) ---'; pkg search -q '^(fvwm3|labwc|icewm)'"
    ), timeout=600, allow_fail=True)
    guest("03-pkg-install-python3", (
        "START=$(date +%s); pkg install -y python3; RC=$?; END=$(date +%s); "
        "echo \"pkg install python3 rc=$RC elapsed_seconds=$((END-START))\"; "
        "ls -l /usr/local/bin/python3* || true; which python3; python3 --version; "
        "pkg info python3 | head -15; exit $RC"
    ), timeout=3600)

    # 2. Transfer project into the disposable guest via tar over SSH (never writes outside /root/moonrise).
    log("=== Transferring project tarball into guest /root/moonrise ===")
    tar_cmd = [
        "tar", "--exclude=.git", "--exclude=node_modules", "--exclude=vm/cache",
        "--exclude=dist", "--exclude=docs/evidence", "-czf", "-", "-C", str(project), ".",
    ]
    untar_remote = "rm -rf /root/moonrise && mkdir -p /root/moonrise && tar -xzf - -C /root/moonrise && ls -la /root/moonrise"
    t0 = time.time()
    t = subprocess.Popen(tar_cmd, stdout=subprocess.PIPE)
    s = subprocess.Popen(ssh_base + [untar_remote], stdin=t.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert t.stdout is not None
    t.stdout.close()
    out, err = s.communicate(timeout=300)
    trc = t.wait(timeout=60)
    (out_dir / "transfer.log").write_bytes(out + b"\n--- stderr ---\n" + err)
    log(f"Transfer done: tar rc={trc}, ssh untar rc={s.returncode}, elapsed={time.time()-t0:.1f}s")
    if trc != 0 or s.returncode != 0:
        raise RuntimeError("Project transfer into guest failed.")

    # 3. Run Phase 2 real ZFS + MRPackage test script inside guest.
    test_rc = guest("04-phase2-zfs-and-mrpkg-tests", "PYTHONPATH=/root/moonrise/native python3 -u /root/moonrise/vm/scripts/phase2-zfs-test.py", timeout=3600, allow_fail=True, stream=True)

    # 4. Pull results back to host before shutdown.
    results_dest = out_dir / "guest-results"
    if results_dest.exists():
        import shutil
        shutil.rmtree(results_dest)
    r = subprocess.run(["scp", "-r", "-i", key, "-P", ssh_port, "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=no", "-o", f"UserKnownHostsFile={kh}", "root@127.0.0.1:/root/phase2-results", str(results_dest)], capture_output=True, text=True, timeout=300)
    log(f"scp results rc={r.returncode}: {r.stderr.strip()}")

    # Capture live framebuffer screenshot of console displaying ZFS list + mfs status before shutdown.
    try:
        qs = subprocess.run([
            sys.executable, str(project / "vm/scripts/qemu_remote.py"), "qmp-screenshot",
            "--qmp", str(run_dir / "qmp.sock"),
            "--ppm", str(out_dir / "console.ppm"),
            "--png", str(out_dir / "console-zfs-mfs-status.png"),
        ], capture_output=True, text=True, timeout=30)
        log(f"QMP screenshot rc={qs.returncode}: {qs.stdout.strip()} {qs.stderr.strip()}")
    except Exception as exc:
        log(f"QMP screenshot exception (non-fatal): {exc}")

    # 5. Post-test read-only verification on guest + graceful shutdown.
    guest("05-post-test-guest-health", "zpool list; zfs list; ls -la /var/tmp/mrtestpool* 2>/dev/null || echo 'test pool vdev cleaned'; df -h", allow_fail=True)
    guest("06-shutdown-guest", "shutdown -p now", timeout=60, allow_fail=True)

    # Wait for QEMU to exit (PSCI poweroff on virt machine).
    qpid_file = run_dir / "qemu.pid"
    exited = False
    if qpid_file.exists():
        qpid = int(qpid_file.read_text().strip())
        for _ in range(30):
            try:
                os.kill(qpid, 0)
            except ProcessLookupError:
                exited = True
                break
            time.sleep(2)
    log(f"QEMU exited after guest shutdown: {exited}")
    summary = {
        "test_rc": test_rc,
        "guest_steps": summary_steps,
        "qemu_exited_cleanly": exited,
        "boot_to_login_seconds": (run_dir / "boot-to-login-seconds").read_text().strip() if (run_dir / "boot-to-login-seconds").exists() else None,
    }
    (out_dir / "orchestrator-summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return test_rc if test_rc != 0 else (0 if exited else 0)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"ORCHESTRATOR ERROR: {exc}", file=sys.stderr)
        raise
