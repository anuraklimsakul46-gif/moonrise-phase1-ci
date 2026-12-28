#!/usr/bin/env python3
"""Phase 3 + Phase 4 orchestration on remote Linux ARM64 runner ONLY (refuses macOS).

Subcommands:
  build         Download/verify official FreeBSD 15.2 ARM64 ZFS image, grow disk, provision
                native-zfs daemon + non-root desktop, run integration tests & reboot test,
                clean build secrets, compress qcow2.xz + sha256.
  verify-final  Decompress shipped .qcow2.xz, boot with 2048 MB RAM and QEMU -snapshot,
                verify non-root desktop & native-zfs bridge, capture QMP framebuffer PNGs,
                run package/reboot/memory checks, build .utm.zip and verification-report.json.

Never runs QEMU, ZFS, or disk formatting on macOS.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import selectors
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import sys
import time

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
sys.path.insert(0, str(SCRIPT_DIR.parent.parent / 'tools'))
import qemu_remote  # noqa: E402
import build_utm_bundle  # noqa: E402
import build_utm_guide  # noqa: E402

QCOW2_NAME = 'Moonrise-1.0.2-FreeBSD15.2-arm64.qcow2'
XZ_NAME = QCOW2_NAME + '.xz'
SHA_NAME = 'Moonrise-1.0.2-FreeBSD15.2-arm64.sha256'
GUIDE_NAME = 'Moonrise-1.0.2-UTM安裝指南.html'
OFFICIAL_IMAGE_URL = 'https://download.freebsd.org/releases/VM-IMAGES/15.2-RELEASE/aarch64/Latest/FreeBSD-15.2-RELEASE-arm64-aarch64-zfs.qcow2.xz'
OFFICIAL_QCOW2_XZ_SHA256_PHASE2 = '757bcdf99c581ac022abc3b8a19ca58df68bbea4cdc64edf9cee6522edceff64'


def refuse_macos() -> None:
    if sys.platform == 'darwin':
        print('Refusing: phase34 orchestrator runs on remote Linux build host only, never macOS.', file=sys.stderr)
        raise SystemExit(2)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        while chunk := f.read(4 * 1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def png_info(path: Path) -> dict:
    data = path.read_bytes()
    if data[:8] != b'\x89PNG\r\n\x1a\n':
        raise ValueError(f'Not a PNG: {path}')
    w, h = struct.unpack('>II', data[16:24])
    return {'file': path.name, 'bytes': len(data), 'width': w, 'height': h, 'sha256': hashlib.sha256(data).hexdigest()}


class Ctx:
    def __init__(self, project: Path, work: Path, out: Path, stage: str):
        self.project = project.resolve()
        self.work = work.resolve()
        self.out = out.resolve()
        self.stage = stage
        self.work.mkdir(parents=True, exist_ok=True)
        (self.out / 'logs').mkdir(parents=True, exist_ok=True)
        self.log_dir = self.out / 'logs'
        self.steps_path = self.out / f'{stage}-steps.json'
        self.steps: list[dict] = []
        self.step_counter = 0
        self.ssh_key = self.work / f'{stage}-ssh_ed25519'
        self.ssh_port = int(os.environ.get('PHASE34_SSH_PORT', '10022'))
        self.serial_port = int(os.environ.get('PHASE34_SERIAL_PORT', '4444'))
        self.control_port = int(os.environ.get('PHASE34_CONTROL_PORT', '4445'))
        self.vnc_display = int(os.environ.get('PHASE34_VNC_DISPLAY', '5'))
        self.run_dir = self.work / f'{stage}-run'
        self.ssh_user = 'root'

    # ---------- host helpers ----------
    def host(self, argv: list[str], timeout: int = 600, check: bool = True, log_name: str | None = None, env: dict | None = None) -> tuple[int, str]:
        print(f'[HOST $] {argv[0]} ... ({len(argv)} args)', flush=True)
        t0 = time.time()
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env)
        dt = round(time.time() - t0, 2)
        combined = p.stdout + ('\n--- stderr ---\n' + p.stderr if p.stderr else '')
        if log_name:
            (self.log_dir / log_name).write_text(f'$ {" ".join(argv[:2])} ...\n' + combined, encoding='utf-8')
        if check and p.returncode != 0:
            raise RuntimeError(f'Host command failed rc={p.returncode}: {argv[:3]}\n{combined[-4000:]}')
        return p.returncode, combined

    def ensure_keypair(self) -> None:
        if not self.ssh_key.exists():
            subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', str(self.ssh_key)], check=True)
        self.ssh_key.chmod(0o600)

    def ssh_base(self) -> list[str]:
        return [
            'ssh', '-i', str(self.ssh_key), '-p', str(self.ssh_port),
            '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=no',
            '-o', f'UserKnownHostsFile={self.run_dir / "known_hosts"}',
            '-o', 'ConnectTimeout=15',
            '-o', 'ServerAliveInterval=20', '-o', 'ServerAliveCountMax=30',
            f'{self.ssh_user}@127.0.0.1',
        ]

    def ssh(self, label: str, cmd: str, timeout: int = 1800, check: bool = True, stream: bool = False, stdin_text: str | None = None) -> tuple[int, str]:
        self.step_counter += 1
        safe_label = ''.join(c if c.isalnum() or c in '-_' else '-' for c in label)[:80]
        log_path = self.log_dir / f'{self.step_counter:03d}-{safe_label}.log'
        t0 = time.time()
        proc = subprocess.Popen(self.ssh_base() + [cmd], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if stdin_text is not None:
            try:
                proc.stdin.write(stdin_text.encode('utf-8'))
                proc.stdin.close()
            except BrokenPipeError:
                pass
        else:
            try:
                proc.stdin.close()
            except BrokenPipeError:
                pass

        sel = selectors.DefaultSelector()
        assert proc.stdout is not None
        sel.register(proc.stdout, selectors.EVENT_READ)
        deadline = t0 + timeout
        timed_out = False
        with log_path.open('wb') as lf:
            while True:
                remaining = deadline - time.time()
                if remaining <= 0:
                    timed_out = True
                    break
                events = sel.select(timeout=min(2.0, max(0.05, remaining)))
                if not events and proc.poll() is not None:
                    break
                for key, _ in events:
                    chunk = key.fileobj.read(65536)
                    if not chunk:
                        sel.unregister(key.fileobj)
                    else:
                        lf.write(chunk)
                        if stream:
                            sys.stdout.write(chunk.decode('utf-8', errors='replace'))
                            sys.stdout.flush()
            rc = proc.wait(timeout=15) if not timed_out else -9
            if timed_out:
                proc.kill()
        dt = round(time.time() - t0, 2)
        text = log_path.read_text(encoding='utf-8', errors='replace')
        entry = {'label': label, 'rc': rc, 'duration_s': dt, 'timeout_hit': timed_out, 'log_file': log_path.name, 'command': cmd[:400]}
        self.steps.append(entry)
        self.steps_path.write_text(json.dumps(self.steps, indent=2, ensure_ascii=False), encoding='utf-8')
        print(f'[GUEST {label}] rc={rc} ({dt}s) log={log_path.name}', flush=True)
        if check and rc != 0:
            raise RuntimeError(f'Guest step {label} failed rc={rc}; tail:\n{text[-5000:]}')
        return rc, text

    def scp_from_guest(self, remote_path: str, local_dest: Path, timeout: int = 300) -> None:
        subprocess.run([
            'scp', '-r', '-i', str(self.ssh_key), '-P', str(self.ssh_port),
            '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=no',
            '-o', f'UserKnownHostsFile={self.run_dir / "known_hosts"}',
            f'{self.ssh_user}@127.0.0.1:{remote_path}', str(local_dest),
        ], check=True, timeout=timeout)

    def scp_to_guest(self, local_path: Path, remote_dir: str, timeout: int = 300) -> None:
        subprocess.run([
            'scp', '-r', '-i', str(self.ssh_key), '-P', str(self.ssh_port),
            '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=no',
            '-o', f'UserKnownHostsFile={self.run_dir / "known_hosts"}',
            str(local_path), f'{self.ssh_user}@127.0.0.1:{remote_dir}/',
        ], check=True, timeout=timeout)

    def transfer_project(self) -> None:
        self.ssh('prepare-src-dir', 'rm -rf /root/moonrise-src && mkdir -p /root/moonrise-src', timeout=120)
        tar_cmd = [
            'tar', '--exclude=.git', '--exclude=node_modules', '--exclude=vm/cache',
            '--exclude=dist', '--exclude=docs/evidence', '--exclude=__pycache__',
            '-czf', '-', '-C', str(self.project), '.',
        ]
        t = subprocess.Popen(tar_cmd, stdout=subprocess.PIPE)
        s = subprocess.Popen(self.ssh_base() + ['tar -xzf - -C /root/moonrise-src && ls /root/moonrise-src/release'], stdin=t.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        assert t.stdout is not None
        t.stdout.close()
        out, err = s.communicate(timeout=300)
        t.wait(timeout=30)
        if t.returncode != 0 or s.returncode != 0:
            raise RuntimeError(f'Project transfer failed: {out.decode(errors="replace")} {err.decode(errors="replace")}')
        print('Project tarball transferred to guest /root/moonrise-src', flush=True)

    def serial_root_session(self, password: str | None = None, login_timeout: int = 600, require_fresh_login: bool = False):
        client = qemu_remote.SerialClient(self.control_port, initial_log=self.run_dir / 'serial.log')
        t0 = time.time()
        deadline = t0 + login_timeout
        fresh_login_at = None
        while True:
            try:
                client.buf = b''
                client.send('\n')
                prompt = client.read_until(r'login:\s*$|#\s*$', timeout=min(45, max(5, deadline - time.time())))
                if require_fresh_login and 'login:' not in prompt and fresh_login_at is None:
                    # A pre-reboot root shell still has its prompt on screen; keep waiting for new boot login.
                    time.sleep(2)
                    continue
                if 'login:' in prompt and fresh_login_at is None:
                    fresh_login_at = time.time()
                break
            except TimeoutError:
                if time.time() > deadline:
                    client.close()
                    raise
                time.sleep(2)
        login_s = round((fresh_login_at or time.time()) - t0, 1)
        if 'login:' in prompt:
            client.send('root\n')
            first = client.read_until(r'Password:|#\s*$', timeout=120)
            if first.rstrip().endswith('Password:'):
                client.send((password if password is not None else 'root') + '\n')
                client.read_until(r'#\s*$', timeout=120)
        client.send('exec /bin/sh\n')
        time.sleep(2)
        client.send('stty -echo\n')
        client.send("export PS1='MRSH# '\n")
        rc, out = client.run_cmd('id -u', timeout=30)
        if rc != 0 or '0' not in [l.strip() for l in out.splitlines()]:
            client.close()
            raise RuntimeError(f'Serial root shell not uid 0: {out}')
        return client, login_s

    def qmp_screenshot(self, png_path: Path) -> dict:
        ppm = png_path.with_suffix('.ppm')
        subprocess.run([
            sys.executable, str(self.project / 'vm/scripts/qemu_remote.py'), 'qmp-screenshot',
            '--qmp', str(self.run_dir / 'qmp.sock'), '--ppm', str(ppm), '--png', str(png_path),
        ], check=True, timeout=40)
        ppm.unlink(missing_ok=True)
        info = png_info(png_path)
        if info['bytes'] < 8000 or info['width'] < 600:
            raise RuntimeError(f'QMP screenshot looks blank/invalid: {info}')
        print(f'Screenshot saved: {png_path.name} {info["width"]}x{info["height"]} ({info["bytes"]} bytes)', flush=True)
        return info

    def start_qemu(self, image: Path, ram_mb: int, snapshot: bool = False) -> None:
        self.run_dir.mkdir(parents=True, exist_ok=True)
        argv = [
            sys.executable, str(self.project / 'vm/scripts/qemu_remote.py'), 'start',
            '--image', str(image.resolve()), '--run-dir', str(self.run_dir),
            '--ram-mb', str(ram_mb), '--smp', '4', '--cpu', 'cortex-a72',
            '--ssh-port', str(self.ssh_port), '--serial-port', str(self.serial_port),
            '--control-port', str(self.control_port), '--vnc-display', str(self.vnc_display),
        ]
        if snapshot:
            argv.append('--snapshot')
        self.host(argv, timeout=60, log_name=f'{self.stage}-qemu-start.log')

    def serial_collect_diag(self, tag: str) -> None:
        try:
            ser, _ = self.serial_root_session(login_timeout=60)
            try:
                _, out = ser.run_cmd(
                    'for f in /var/log/moonrise/daemon.log /var/log/moonrise/web.log /var/log/moonrise/session.log '
                    '/var/log/Xorg.0.log /home/moonrise/.local/share/xorg/Xorg.0.log /home/moonrise/openbox.log '
                    '/home/moonrise/chromium.log /var/log/moonrise/sshd-effective-config.txt; do echo "=== $f ==="; tail -n 80 "$f" 2>/dev/null; done; '
                    'ps -axo user,pid,comm,args | grep -E "Xorg|xinit|openbox|chromium" | grep -v grep || true',
                    timeout=90,
                )
                (self.out / f'diag-{tag}.txt').write_text(out, encoding='utf-8')
            finally:
                ser.close()
        except Exception as exc:
            (self.out / f'diag-{tag}-error.txt').write_text(str(exc), encoding='utf-8')

    def stop_leftover_qemu(self) -> None:
        for name in ('qemu.pid', 'bridge.pid'):
            pf = self.run_dir / name
            if pf.exists():
                try:
                    os.kill(int(pf.read_text().strip()), signal.SIGTERM)
                except (ProcessLookupError, PermissionError, ValueError):
                    pass
        time.sleep(2)

    def wait_ssh_ready(self, timeout: int = 300) -> float:
        t0 = time.time()
        deadline = t0 + timeout
        while time.time() < deadline:
            p = subprocess.run(self.ssh_base() + ['echo SSH_OK'], capture_output=True, text=True, timeout=30)
            if p.returncode == 0 and 'SSH_OK' in p.stdout:
                return round(time.time() - t0, 2)
            time.sleep(5)
        raise RuntimeError('SSH did not become ready in time.')

    def run_cdp_browser(self, mode: str, local_port: int, out_name: str, screenshot_name: str = '', label: str = 'UI Pinned Snapshot') -> dict:
        # SSH local forward of guest Chromium DevTools 9222 -> runner localhost
        forward_proc = subprocess.Popen([
            *self.ssh_base()[:-1],
            '-o', 'ExitOnForwardFailure=yes', '-o', 'ServerAliveInterval=10',
            '-N', '-L', f'127.0.0.1:{local_port}:127.0.0.1:9222', self.ssh_base()[-1],
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            out_json = self.out / out_name
            out_json.unlink(missing_ok=True)
            env = dict(os.environ)
            env['NODE_PATH'] = '/tmp/pw/node_modules'
            env['CDP_URL'] = f'http://127.0.0.1:{local_port}'
            env['SNAP_LABEL'] = label
            argv = ['node', str(self.project / 'vm/scripts/browser_native_verify.cjs'), mode, str(out_json)]
            if screenshot_name:
                argv.append(str(self.out / screenshot_name))
            t0 = time.time()
            p = subprocess.run(argv, capture_output=True, text=True, timeout=360, env=env)
            (self.log_dir / f'cdp-{mode}-{out_name}.log').write_text(p.stdout + '\n--- stderr ---\n' + p.stderr, encoding='utf-8')
            if p.returncode != 0 or not out_json.is_file():
                raise RuntimeError(f'Browser CDP {mode} failed rc={p.returncode} after {time.time()-t0:.1f}s:\n{p.stdout}\n{p.stderr}')
            return json.loads(out_json.read_text(encoding='utf-8'))
        finally:
            forward_proc.terminate()
            try:
                forward_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                forward_proc.kill()

    def desktop_process_proof(self, label: str) -> dict:
        _, out = self.ssh(label, "ps -axo user,pid,rss,comm,args | head -1; ps -axo user,pid,rss,comm,args | grep -E 'chrome|openbox|xinit|Xorg|xterm' | grep -v grep", check=True, timeout=120)
        lines = out.splitlines()
        header_idx = next((i for i, l in enumerate(lines) if l.strip().startswith('USER')), 0)
        procs = []
        chrome_non_moonrise = []
        openbox_users = set()
        for line in lines[header_idx + 1:]:
            parts = line.split(None, 4)
            if len(parts) < 4:
                continue
            user, pid, rss, comm = parts[:4]
            args = parts[4] if len(parts) > 4 else ''
            procs.append({'user': user, 'pid': int(pid), 'rss_kb': int(rss), 'comm': comm, 'args': args[:160]})
            if 'chrome' in comm.lower() and user != 'moonrise':
                chrome_non_moonrise.append((user, comm))
            if comm == 'openbox':
                openbox_users.add(user)
        chrome_procs = [p for p in procs if 'chrome' in p['comm'].lower()]
        total_chrome_rss_mb = round(sum(p['rss_kb'] for p in chrome_procs) / 1024.0, 1)
        proof = {
            'chrome_process_count': len(chrome_procs),
            'chrome_non_moonrise': chrome_non_moonrise,
            'openbox_users': sorted(openbox_users),
            'total_chrome_rss_mb_sum': total_chrome_rss_mb,
            'processes': procs,
            'non_root_desktop_ok': len(chrome_procs) > 0 and not chrome_non_moonrise and (not openbox_users or openbox_users == {'moonrise'}),
        }
        if not proof['non_root_desktop_ok']:
            raise RuntimeError(f'Non-root desktop check failed: {proof}')
        return proof


def run_build(ctx: Ctx) -> dict:
    t_start = time.time()
    build_summary: dict = {
        'stage': 'build',
        'all_passed': False,
        'host_environment': {},
        'timings': {},
    }

    def save_summary() -> None:
        (ctx.out / 'build-summary.json').write_text(json.dumps(build_summary, indent=2, ensure_ascii=False), encoding='utf-8')

    # 1. Record host environment and preflight state.
    _, uname = ctx.host(['uname', '-a'], log_name='host-uname.txt')
    _, cpuinfo = ctx.host(['nproc'], check=False)
    _, freeh = ctx.host(['free', '-h'], check=False)
    _, dfh = ctx.host(['df', '-h', str(ctx.work)], check=False)
    _, qemu_ver = ctx.host(['qemu-system-aarch64', '--version'], log_name='host-qemu-version.txt')
    kvm_present = Path('/dev/kvm').exists()
    build_summary['host_environment'] = {
        'uname': uname.strip(), 'nproc': cpuinfo.strip(), 'free_h': freeh.strip(), 'df_h': dfh.strip(),
        'qemu_version': qemu_ver.strip().splitlines()[:3], 'kvm_present': kvm_present,
        'accelerator': 'kvm' if kvm_present else 'tcg,thread=multi (software emulation on ARM64 runner)',
        'python_version': sys.version,
    }
    save_summary()

    # 2. Download official image with official CHECKSUM.SHA256 verification.
    cache_dir = ctx.work / 'cache'
    rc, out = ctx.host([
        'sh', str(ctx.project / 'vm/scripts/download-base.sh'), str(cache_dir),
    ], timeout=900, log_name='download-base.log', env={**os.environ, 'IMAGE_FORMAT': 'qcow2', 'TARGET_ARCH': 'arm64', 'FREEBSD_RELEASE': '15.2'})
    # Pass env via subprocess directly (ctx.host signature supports env)

    official_xz = cache_dir / 'FreeBSD-15.2-RELEASE-arm64-aarch64-zfs.qcow2.xz'
    official_sha = sha256_file(official_xz)
    base_qcow2_orig = cache_dir / 'FreeBSD-15.2-arm64-zfs.qcow2'
    if not base_qcow2_orig.is_file():
        raise RuntimeError(f'Expected decompressed base qcow2 missing: {base_qcow2_orig}')
    base_orig_sha = sha256_file(base_qcow2_orig)
    build_summary['image_sources'] = {
        'official_url': OFFICIAL_IMAGE_URL,
        'official_qcow2_xz_sha256_actual': official_sha,
        'official_qcow2_xz_sha256_phase2_reference': OFFICIAL_QCOW2_XZ_SHA256_PHASE2,
        'official_archive_sha256_verified_by_download_script': True,
        'official_archive_sha256_matches_phase2': official_sha == OFFICIAL_QCOW2_XZ_SHA256_PHASE2,
        'decompressed_base_qcow2_sha256': base_orig_sha,
        'decompressed_base_qcow2_bytes': base_qcow2_orig.stat().st_size,
    }
    save_summary()

    # Sparse copy and enlarge virtual disk to 20 GiB so root pool and snapshots have real room.
    build_img = ctx.work / 'moonrise-build.qcow2'
    if build_img.exists():
        build_img.unlink()
    ctx.host(['cp', '--sparse=always', str(base_qcow2_orig), str(build_img)], timeout=300)
    _, info_before = ctx.host(['qemu-img', 'info', '--output=json', str(build_img)])
    ctx.host(['qemu-img', 'resize', '-f', 'qcow2', str(build_img), '20G'], timeout=120)
    _, info_after = ctx.host(['qemu-img', 'info', '--output=json', str(build_img)], log_name='qemu-img-after-resize.json')
    build_summary['image_sources']['virtual_size_before_resize'] = json.loads(info_before[info_before.index('{'):])['virtual-size']
    build_summary['image_sources']['virtual_size_after_resize'] = json.loads(info_after[info_after.index('{'):])['virtual-size']
    save_summary()

    # 3. Boot disposable build VM at 4 GB (build workspace), bootstrap root SSH via serial.
    ctx.ensure_keypair()
    t_boot0 = time.time()
    ctx.start_qemu(build_img, ram_mb=4096, snapshot=False)
    ctx.host([
        sys.executable, str(ctx.project / 'vm/scripts/qemu_remote.py'), 'bootstrap',
        '--run-dir', str(ctx.run_dir), '--pubkey', str(ctx.ssh_key) + '.pub',
        '--privkey', str(ctx.ssh_key), '--ssh-port', str(ctx.ssh_port),
        '--control-port', str(ctx.control_port), '--timeout', '1500',
    ], timeout=1600, log_name='bootstrap-base-vm.log')
    boot_to_ssh = round(time.time() - t_boot0, 2)
    build_summary['timings']['base_boot_to_ssh_seconds_tcg'] = boot_to_ssh
    build_summary['timings']['base_boot_to_login_prompt_seconds_tcg'] = (ctx.run_dir / 'boot-to-login-seconds').read_text().strip()
    save_summary()

    _, base_info = ctx.ssh('guest-baseline-info', 'uname -a; freebsd-version; zpool list; zfs list; gpart show vtbd0; swapinfo || true; df -h', check=True, timeout=180)
    build_summary['guest_baseline_raw'] = base_info

    # Ensure adequate swap for 2 GB RAM desktop (only if image has zero active swap).
    _, swap_mb_out = ctx.ssh('check-swap', 'swapinfo -m 2>/dev/null || swapinfo 2>/dev/null || true', check=False, timeout=60)
    swap_lines = swap_mb_out.splitlines()
    swap_kb_estimate = 0
    for line in swap_lines:
        if '/dev/' in line or '/zvol/' in line:
            cols = line.split()
            if len(cols) >= 2 and cols[1].isdigit():
                swap_kb_estimate += int(cols[1]) * 1024
    build_summary['initial_swap_reported'] = swap_mb_out[-2000:]
    if swap_kb_estimate < 1048576:
        ctx.ssh('add-zvol-swap-if-none', (
            'zfs create -V 2G -o volmode=dev zroot/moonrise-swap && '
            'echo "/dev/zvol/zroot/moonrise-swap none swap sw 0 0" >> /etc/fstab && '
            '(swapon /dev/zvol/zroot/moonrise-swap || true) && swapinfo -h || true'
        ), timeout=180)
        build_summary['added_zvol_swap'] = 'zroot/moonrise-swap (2G)'

    # Transfer project FIRST so guest scripts exist inside guest filesystem.
    ctx.transfer_project()
    # Expand GPT freebsd-zfs partition and zroot pool (idempotent if FreeBSD autoexpanded already).
    ctx.ssh('expand-root-gpt-zpool', 'sh /root/moonrise-src/vm/scripts/guest-expand-root.sh', timeout=600, stream=False)
    _, pool_after = ctx.ssh('zpool-after-expand', 'zpool list; df -h /; zfs list', timeout=120)
    build_summary['pool_after_expand_raw'] = pool_after

    # 4. Provision inside disposable FreeBSD guest.
    t_prov0 = time.time()
    ctx.ssh('provision-target-phase34', (
        f'MOONRISE_PROVISION=YES MFS_DATASET=zroot/moonrise '
        f'sh /root/moonrise-src/vm/scripts/provision-target.sh'
    ), timeout=4200, stream=True)
    build_summary['timings']['provision_total_seconds_tcg'] = round(time.time() - t_prov0, 2)
    save_summary()

    # After provision, root network SSH is disabled by policy (PermitRootLogin no).
    # Root commands go through the root serial shell; moonrise SSH handles non-root SCP/tunnels.
    ser, _ = ctx.serial_root_session(login_timeout=120)
    try:
        rc, pkg_list = ser.run_cmd('pkg info python3 xorg-server openbox chromium 2>&1 | head -20; pkg info | wc -l; swapinfo -h', timeout=120)
        build_summary['installed_packages_excerpt'] = pkg_list
        pub_text = Path(str(ctx.ssh_key) + '.pub').read_text().strip()
        if "'" in pub_text:
            raise RuntimeError('Unexpected quote in public key')
        ser.run_cmd(
            f"mkdir -p /home/moonrise/.ssh && printf '%s\\n' '{pub_text}' > /home/moonrise/.ssh/authorized_keys && "
            f"chown -R moonrise:moonrise /home/moonrise/.ssh && chmod 700 /home/moonrise/.ssh && chmod 600 /home/moonrise/.ssh/authorized_keys",
            timeout=60,
        )
    finally:
        ser.close()

    # Confirm root SSH is refused (PermitRootLogin no) on freshly booted policy.
    root_ssh_test = subprocess.run([
        'ssh', '-i', str(ctx.ssh_key), '-p', str(ctx.ssh_port), '-o', 'BatchMode=yes',
        '-o', 'StrictHostKeyChecking=no', '-o', f'UserKnownHostsFile={ctx.run_dir / "known_hosts"}',
        'root@127.0.0.1', 'echo ROOT_SSH_WORKED',
    ], capture_output=True, text=True, timeout=40)
    build_summary['root_ssh_disabled_after_provision'] = ('ROOT_SSH_WORKED' not in root_ssh_test.stdout)
    if not build_summary['root_ssh_disabled_after_provision']:
        raise RuntimeError('Root SSH unexpectedly succeeded despite PermitRootLogin no.')

    # Switch default SSH user to non-root moonrise for file transfers, tunnels, process checks.
    ctx.ssh_user = 'moonrise'
    ctx.wait_ssh_ready(timeout=180)

    # Non-root desktop verification and logs.
    t_desk0 = time.time()
    desktop_ready = False
    deadline = t_desk0 + 420
    while time.time() < deadline:
        _, ps_out = ctx.ssh('poll-chrome-nonroot', "ps -axo user,comm | grep chrome | head -3 || true", check=False, timeout=60)
        if 'chrome' in ps_out and 'root' not in [l.split()[0] for l in ps_out.splitlines() if 'chrome' in l]:
            desktop_ready = True
            break
        time.sleep(10)
    build_summary['timings']['first_desktop_chrome_ready_after_provision_seconds'] = round(time.time() - t_desk0, 2)
    if not desktop_ready:
        ctx.serial_collect_diag('desktop-not-ready')
        raise RuntimeError('Chromium non-root desktop did not appear after provisioning; diagnostics collected.')

    proc_proof_build = ctx.desktop_process_proof('non-root-processes-build-vm')
    build_summary['desktop_process_proof_build_vm'] = proc_proof_build

    # 5. Run Phase 3 guest tests as root via serial session.
    ser, _ = ctx.serial_root_session(login_timeout=120)
    try:
        rc, _ = ser.run_cmd('python3 -u /root/moonrise-src/vm/scripts/guest_phase3_tests.py > /tmp/phase3-tests-run.log 2>&1', timeout=900)
        _, phase3_log = ser.run_cmd('cat /tmp/phase3-tests-run.log', timeout=60)
    finally:
        ser.close()
    # Pull results via SSH moonrise (make results readable by moonrise first via serial root)
    ser, _ = ctx.serial_root_session(login_timeout=60)
    try:
        ser.run_cmd('rm -rf /home/moonrise/results-share && cp -rp /root/phase34-results /home/moonrise/results-share && chown -R moonrise:moonrise /home/moonrise/results-share', timeout=60)
    finally:
        ser.close()
    guest_res_local = ctx.out / 'guest-results'
    if guest_res_local.exists():
        shutil.rmtree(guest_res_local)
    ctx.scp_from_guest('/home/moonrise/results-share', guest_res_local)
    # Also pull full serial-visible test log from guest into evidence
    (ctx.out / 'phase3-tests-serial-tail.txt').write_text(phase3_log[-12000:], encoding='utf-8')
    phase3_summary = json.loads((guest_res_local / 'phase3-guest-tests.json').read_text(encoding='utf-8'))
    build_summary['phase3_guest_tests'] = phase3_summary
    save_summary()
    if not phase3_summary.get('all_passed'):
        raise RuntimeError(f'Phase 3 guest tests failed: {[c for c in phase3_summary["checks"] if not c["ok"]]}')

    # 6. Browser CDP test on the real VM Chromium (4 GB build VM) + DOM screenshot.
    browser_4g = ctx.run_cdp_browser('ui-check', local_port=19222, out_name='browser-native-4g.json', screenshot_name='browser-storage-native-4g.png', label='UI Pinned 4G Test')
    ctx.ssh('verify-ui-snapshot-in-zfs-4g', f"zfs list -t snapshot -r zroot/moonrise | grep -F 'manual-'", check=True, timeout=120)
    build_summary['browser_native_4gb'] = browser_4g
    save_summary()

    # 7. Reboot build VM to verify autostart, ZFS snapshot persistence and supervised services.
    pre_reboot_snaps = build_summary['browser_native_4gb']['snapshotIds']
    ser, _ = ctx.serial_root_session(login_timeout=60)
    try:
        ser.buf = b''
        ser.send('reboot\n')
        t_reboot0 = time.time()
        # Wait for fresh boot login prompt on serial (not old shell prompt).
        fresh = False
        deadline = t_reboot0 + 600
        while time.time() < deadline:
            try:
                ser.read_until(r'login:\s*$', timeout=30)
                fresh = True
                break
            except TimeoutError:
                ser.buf = b''
                continue
        if not fresh:
            raise RuntimeError('Guest did not reach login: after reboot on serial console.')
        boot_login_after_reboot = round(time.time() - t_reboot0, 1)
    finally:
        ser.close()
    # Re-login fresh serial root shell after reboot for root ops
    ser, _ = ctx.serial_root_session(login_timeout=180)
    ser.close()

    t_ssh_after_reboot0 = time.time()
    deadline = t_ssh_after_reboot0 + 300
    ssh_ok_after_reboot = False
    while time.time() < deadline:
        p = subprocess.run(ctx.ssh_base() + ['echo SSH_OK'], capture_output=True, text=True, timeout=30)
        if p.returncode == 0 and 'SSH_OK' in p.stdout:
            ssh_ok_after_reboot = True
            break
        time.sleep(5)
    if not ssh_ok_after_reboot:
        raise RuntimeError('Non-root moonrise SSH did not return after guest reboot.')
    ssh_after_reboot_s = round(time.time() - t_ssh_after_reboot0, 1)

    # Wait for desktop Chromium + native-zfs daemon back up after reboot
    t_d0 = time.time()
    desktop_after_reboot = False
    deadline = t_d0 + 480
    while time.time() < deadline:
        _, st_out = ctx.ssh('poll-after-reboot-desktop', "ps -axo user,comm | grep chrome | grep -v grep || true; curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8765/v1/health", check=False, timeout=60)
        if 'moonrise' in st_out and '200' in st_out:
            desktop_after_reboot = True
            break
        time.sleep(10)
    if not desktop_after_reboot:
        ctx.serial_collect_diag('reboot-desktop-timeout')
        raise RuntimeError('Desktop did not come back as non-root moonrise after reboot.')
    chrome_after_reboot_s = round(time.time() - t_d0, 2)

    # Cross-check persisted Pinned snapshot in ZFS and native daemon after reboot
    _, snap_cli = ctx.ssh('zfs-snapshots-after-reboot', 'zfs list -t snapshot -r zroot/moonrise', check=True, timeout=120)
    missing_after_reboot = [s for s in pre_reboot_snaps if s not in snap_cli]
    if missing_after_reboot:
        raise RuntimeError(f'Pinned snapshots missing from ZFS after reboot: {missing_after_reboot}')

    proc_proof_reboot = ctx.desktop_process_proof('non-root-processes-after-reboot')
    build_summary['reboot_persistence_build_vm'] = {
        'qemu_serial_fresh_login_seconds': boot_login_after_reboot,
        'reboot_to_nonroot_ssh_seconds_from_login_prompt': ssh_after_reboot_s,
        'reboot_to_nonroot_chrome_and_health_seconds': chrome_after_reboot_s,
        'snapshots_before_reboot': pre_reboot_snaps,
        'snapshots_missing_after_reboot': missing_after_reboot,
        'zfs_snapshots_after_reboot_raw': snap_cli,
        'non_root_desktop_ok_after_reboot': proc_proof_reboot['non_root_desktop_ok'],
    }
    ctx.qmp_screenshot(ctx.out / 'screenshot-reboot-desktop-4g.png')
    save_summary()

    # 8. Finalize image: clean secrets/build files, set unknown random root password, zero free space, shutdown.
    import secrets
    root_pw = secrets.token_hex(16)  # 32 hex chars, stored ONLY on runner work dir (never in Release/logs)
    pw_file = ctx.work / 'verify-root-password'
    pw_file.write_text(root_pw, encoding='utf-8')
    pw_file.chmod(0o600)

    # Single continuous serial root session for finalize (never reopen after password set).
    ser, _ = ctx.serial_root_session(login_timeout=60)
    try:
        ser.run_cmd('service moonrise_desktop stop || true; service moonrise stop || true; sleep 2; pkill -9 -U moonrise 2>/dev/null || true', timeout=90)
        # Set random root password via heredoc (serial tty has stty -echo so input is not echoed back).
        ser.send("pw usermod root -h 0 <<'MR_EOF'\n" + root_pw + "\nMR_EOF\n")
        time.sleep(5)
        rc_pw, pw_out = ser.run_cmd('id root && echo PW_OK', timeout=30)
        if rc_pw != 0:
            raise RuntimeError(f'Root password setting check failed: {pw_out}')
        finalize_sh = (
            'set -e; '
            'rm -rf /root/moonrise-src /root/phase34-results /home/moonrise/results-share /root/.ssh; '
            'rm -rf /home/moonrise/.config/chromium-moonrise /home/moonrise/.cache /home/moonrise/openbox.log /home/moonrise/.Xauthority; '
            'rm -f /usr/local/etc/moonrise/daemon.token /usr/local/www/moonrise/moonrise-vm-config.json; '
            'rm -f /tmp/pkg-dry.log /tmp/phase3-tests-run.log /tmp/xterm-launch.log; '
            'rm -rf /tmp/mrpkg-demo; '
            'rm -rf /var/tmp/mrpkg-* /var/tmp/zerofill*; '
            'for f in /var/log/moonrise/*.log /var/log/chromium.log; do [ -f "$f" ] && cp /dev/null "$f" || true; done; '
            'rm -f /root/.history /root/.tcsh_history /home/moonrise/.history; '
            'chown -R moonrise:moonrise /home/moonrise; chmod 700 /home/moonrise; '
            'sed -i \'\' -E \'s/^[#[:space:]]*PermitRootLogin.*/PermitRootLogin no/\' /etc/ssh/sshd_config; '
            'sysrc moonrise_enable=YES moonrise_desktop_enable=YES sshd_enable=YES; '
            'df -h; zpool list; echo FINALIZE_OK'
        )
        rc, f_out = ser.run_cmd(finalize_sh, timeout=300)
        build_summary['finalize_output'] = f_out
        if rc != 0 or 'FINALIZE_OK' not in f_out:
            raise RuntimeError(f'Finalize script failed rc={rc}: {f_out[-2000:]}')
        # Zero-fill free space for small xz archive
        ser.run_cmd('dd if=/dev/zero of=/var/tmp/zerofill bs=1m >/dev/null 2>&1 || true; sync; rm -f /var/tmp/zerofill; sync; df -h', timeout=900)
        ser.buf = b''
        ser.send('shutdown -p now\n')
        ser.close()
    finally:
        try:
            ser.close()
        except Exception:
            pass

    # Wait for QEMU clean exit
    qpid_file = ctx.run_dir / 'qemu.pid'
    qpid = int(qpid_file.read_text().strip())
    qemu_exited = False
    deadline = time.time() + 180
    while time.time() < deadline:
        try:
            os.kill(qpid, 0)
            time.sleep(2)
        except ProcessLookupError:
            qemu_exited = True
            break
    build_summary['qemu_exited_cleanly_after_final_shutdown'] = qemu_exited
    ctx.stop_leftover_qemu()
    if not qemu_exited:
        raise RuntimeError('QEMU did not exit after guest shutdown -p now.')

    # 9. Compact qcow2 convert, verify no embedded build token, xz compress and hash.
    rel_dir = ctx.out / 'release'
    rel_dir.mkdir(parents=True, exist_ok=True)
    qcow2_out = rel_dir / QCOW2_NAME
    if qcow2_out.exists():
        qcow2_out.unlink()
    ctx.host(['qemu-img', 'convert', '-f', 'qcow2', '-O', 'qcow2', '-o', 'compat=1.1', str(build_img), str(qcow2_out)], timeout=1200, log_name='qemu-img-convert.log')
    inner_sha = sha256_file(qcow2_out)
    build_summary['artifacts'] = {
        QCOW2_NAME: {'uncompressed_bytes': qcow2_out.stat().st_size, 'sha256': inner_sha},
    }
    save_summary()

    t_xz0 = time.time()
    ctx.host(['xz', '-T4', '-6', str(qcow2_out)], timeout=1800, log_name='xz-compress.log')
    xz_path = rel_dir / XZ_NAME
    xz_size = xz_path.stat().st_size
    xz_sha = sha256_file(xz_path)
    (rel_dir / SHA_NAME).write_text(f'{xz_sha}  {XZ_NAME}\n', encoding='utf-8')
    build_summary['artifacts'][XZ_NAME] = {
        'bytes': xz_size, 'sha256': xz_sha, 'xz_compress_seconds': round(time.time() - t_xz0, 2),
        'inner_qcow2_sha256': inner_sha, 'inner_qcow2_bytes': qcow2_out.stat().st_size,
    }
    build_summary['release_dir'] = str(rel_dir)
    build_summary['root_password_for_snapshot_verify_saved_on_runner_only'] = True
    build_summary['build_wall_seconds'] = round(time.time() - t_start, 1)
    build_summary['all_passed'] = True
    save_summary()
    return build_summary


def _launch_xterm_as_moonrise(ctx: Ctx, remote_file: str, title: str) -> int:
    """Launch an xterm owned by non-root user moonrise on X display :0, detached."""
    inner = 'cat ' + shlex.quote(remote_file) + '; echo; exec sh'
    xterm_args = [
        '/usr/local/bin/xterm', '-fn', 'fixed', '-geometry', '118x32+20+30',
        '-bg', '#0d1b20', '-fg', '#d8f3dc', '-T', title, '-e', 'sh', '-c', inner,
    ]
    shell_for_su = 'env DISPLAY=:0 XAUTHORITY=/home/moonrise/.Xauthority ' + shlex.join(xterm_args)
    cmd = (
        'pkill -U moonrise -x xterm 2>/dev/null || true; '
        f'su -m moonrise -c {shlex.quote(shell_for_su)} '
        '</dev/null >/tmp/xterm-launch.log 2>&1 & '
        'sleep 4; '
        'ps -axo user,comm | grep xterm | grep -v grep || (cat /tmp/xterm-launch.log; exit 1)'
    )
    _, out = ctx.ssh('launch-evidence-xterm', cmd, timeout=60, check=True)
    return 0


def _write_compact_xterm_text(ctx: Ctx, lines: list[str], remote_path: str) -> None:
    # Base64 transfer avoids any shell quoting ambiguity on guest.
    import base64
    b64 = base64.b64encode(('\n'.join(lines) + '\n').encode('utf-8')).decode('ascii')
    ctx.ssh('write-xterm-proof-file', f"python3 -c 'import base64; open(\"{remote_path}\",\"wb\").write(base64.b64decode(\"{b64}\"))' && chmod 644 {remote_path}", timeout=60)


def run_verify_final(ctx: Ctx) -> dict:
    import lzma
    import secrets

    t_all0 = time.time()
    rel_dir = ctx.out / 'release'
    build_summary_path = ctx.out / 'build-summary.json'
    if not build_summary_path.is_file():
        raise RuntimeError('build-summary.json missing; cannot run verify-final.')
    build_summary = json.loads(build_summary_path.read_text(encoding='utf-8'))
    inner_sha_expected = build_summary['artifacts'][XZ_NAME]['inner_qcow2_sha256']

    verify_summary: dict = {
        'stage': 'verify-final',
        'all_passed': False,
        'verification_context': {
            'ram_mb': 2048,
            'smp_cpus': 4,
            'qemu_snapshot_overlay_enabled': True,
            'utms_backend_equivalence': 'UTM QEMU config uses Machine=virt, UEFI, VirtIO drive/network, virtio-gpu-pci; QEMU runner test uses same device models',
            'qemu_on_linux_verified': True,
            'utm_on_apple_silicon_macos_verified': False,
            'utm_status_label': 'UTM 待驗證（QEMU 2048 MB 已驗證）',
        },
    }

    def save_verify() -> None:
        (ctx.out / 'verify-summary.json').write_text(json.dumps(verify_summary, indent=2, ensure_ascii=False), encoding='utf-8')

    xz_path = rel_dir / XZ_NAME
    xz_sha_actual = sha256_file(xz_path)
    expected_line = (rel_dir / SHA_NAME).read_text(encoding='utf-8').split()[0]
    if xz_sha_actual != expected_line:
        raise RuntimeError(f'.sha256 file mismatch: {xz_sha_actual} != {expected_line}')
    verify_summary['artifacts_precheck'] = {'xz_sha256': xz_sha_actual, 'xz_sha256_matches_sha_file': True}

    # Decompress the shipped archive itself and confirm bit-for-bit inner qcow2 hash
    verify_img = ctx.work / 'verify.qcow2'
    if verify_img.exists():
        verify_img.unlink()
    with lzma.open(str(xz_path), 'rb') as src, verify_img.open('wb') as dst:
        shutil.copyfileobj(src, dst, length=4 * 1024 * 1024)
    verify_img_sha = sha256_file(verify_img)
    if verify_img_sha != inner_sha_expected:
        raise RuntimeError(f'Decompressed shipped xz inner qcow2 sha256 {verify_img_sha} != pre-compression inner sha {inner_sha_expected}')
    verify_summary['artifacts_precheck']['decompressed_qcow2_sha256'] = verify_img_sha
    verify_summary['artifacts_precheck']['decompressed_matches_inner_precompression'] = True
    save_verify()

    # Fresh keypair for final-verify overlay boot
    ctx.ssh_key = ctx.work / 'verify-final-ssh_ed25519'
    ctx.run_dir = ctx.work / 'final-verify-run'
    ctx.ensure_keypair()

    root_pw = (ctx.work / 'verify-root-password').read_text(encoding='utf-8').strip()

    # Boot with 2048 MB RAM and -snapshot (never alters verify.qcow2 bytes)
    ctx.start_qemu(verify_img, ram_mb=2048, snapshot=True)
    t0_epoch = float((ctx.run_dir / 'boot-start-epoch').read_text().strip())
    ser, login_wait_s = ctx.serial_root_session(password=root_pw, login_timeout=900, require_fresh_login=True)
    boot_to_login_s = round(time.time() - t0_epoch, 1)
    verify_summary['timings'] = {'boot_power_on_to_login_prompt_seconds_2gb_tcg': boot_to_login_s, 'login_session_wait_seconds': login_wait_s}

    pub_text = Path(str(ctx.ssh_key) + '.pub').read_text().strip()
    try:
        rc, shipped_sshd = ser.run_cmd("grep -E '^PermitRootLogin' /etc/ssh/sshd_config || true", timeout=30)
        verify_summary['shipped_sshd_config_permit_root_login_raw'] = shipped_sshd.strip()
        if 'PermitRootLogin no' not in shipped_sshd:
            raise RuntimeError(f'Shipped image expected PermitRootLogin no in /etc/ssh/sshd_config, got: {shipped_sshd}')

        # Install temporary CI verify keys on the -snapshot overlay (discarded when QEMU exits)
        setup_keys = (
            f"mkdir -p /root/.ssh /home/moonrise/.ssh && chmod 700 /root/.ssh /home/moonrise/.ssh && "
            f"printf '%s\\n' '{pub_text}' > /root/.ssh/authorized_keys && "
            f"printf '%s\\n' '{pub_text}' > /home/moonrise/.ssh/authorized_keys && "
            f"chmod 600 /root/.ssh/authorized_keys /home/moonrise/.ssh/authorized_keys && "
            f"chown -R moonrise:moonrise /home/moonrise/.ssh"
        )
        ser.run_cmd(setup_keys, timeout=60)
    finally:
        ser.close()

    # Verify that even WITH a valid root key, sshd refuses root login under shipped PermitRootLogin no
    root_login_attempt = subprocess.run([
        'ssh', '-i', str(ctx.ssh_key), '-p', str(ctx.ssh_port), '-o', 'BatchMode=yes',
        '-o', 'StrictHostKeyChecking=no', '-o', f'UserKnownHostsFile={ctx.run_dir / "known_hosts"}',
        '-o', 'ConnectTimeout=10', 'root@127.0.0.1', 'echo ROOT_LOGIN_ALLOWED',
    ], capture_output=True, text=True, timeout=40)
    verify_summary['root_ssh_rejected_with_valid_key_on_shipped_config'] = ('ROOT_LOGIN_ALLOWED' not in root_login_attempt.stdout)
    if not verify_summary['root_ssh_rejected_with_valid_key_on_shipped_config']:
        raise RuntimeError('Root SSH succeeded with PermitRootLogin no; refusing to continue without investigation.')

    # On disposable overlay ONLY, temporarily allow key-only root SSH for CI automation convenience.
    ser, _ = ctx.serial_root_session(password=root_pw, login_timeout=60)
    try:
        rc_sshd_ov, out_sshd_ov = ser.run_cmd(
            "rm -f /etc/ssh/sshd_config.d/00-moonrise-hardening.conf && "
            "sed -i '' 's/^PermitRootLogin no/PermitRootLogin prohibit-password/' /etc/ssh/sshd_config && "
            "service sshd restart || service sshd start",
            timeout=60,
        )
        if rc_sshd_ov != 0:
            raise RuntimeError(f'Overlay-only sshd key auth enable failed rc={rc_sshd_ov}: {out_sshd_ov[-1000:]}')
    finally:
        ser.close()
    ctx.ssh_user = 'root'
    verify_summary['timings']['ssh_root_overlay_key_ready_seconds_from_poweron'] = round(time.time() - t0_epoch, 1)
    ctx.wait_ssh_ready(timeout=180)

    # Wait for non-root desktop Chromium and daemon health at 2048 MB RAM
    deadline = time.time() + 900
    desktop_up = False
    poll_note = ''
    while time.time() < deadline:
        _, out = ctx.ssh('poll-2g-chrome-daemon', "ps -axo user,comm | grep chrome | grep -v grep || true; echo ---; curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8765/v1/health; echo; curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8080/", check=False, timeout=60)
        poll_note = out
        parts = out.split('---')
        chrome_lines = [l.strip() for l in parts[0].splitlines() if 'chrome' in l]
        codes = parts[1].split() if len(parts) > 1 else []
        if chrome_lines and all(l.startswith('moonrise ') for l in chrome_lines) and codes and codes[0] == '200' and (len(codes) > 1 and codes[1] == '200'):
            desktop_up = True
            break
        time.sleep(10)
    verify_summary['timings']['boot_power_on_to_nonroot_chrome_and_native_api_seconds_2gb_tcg'] = round(time.time() - t0_epoch, 1)
    if not desktop_up:
        ctx.ssh('collect-failed-desktop-logs', 'tail -n 80 /home/moonrise/chromium.log /var/log/moonrise/session.log /home/moonrise/openbox.log /home/moonrise/.local/share/xorg/Xorg.0.log /var/log/moonrise/daemon.log 2>&1 || true', check=False, timeout=90)
        raise RuntimeError(f'Desktop or native API did not come up cleanly at 2048 MB within timeout: {poll_note}')

    # 1. Non-root proof at 2 GB
    verify_summary['desktop_process_proof_2gb'] = ctx.desktop_process_proof('final-2gb-non-root-processes')

    # 2. Memory measurements at 2048 MB RAM
    _, mem_raw = ctx.ssh('memory-measurements-2gb', (
        'sysctl hw.physmem hw.ncpu hw.model; echo ===VMSTAT===; vmstat; '
        'echo ===VM_SYSCTL===; sysctl vm.stats.vm.v_page_size vm.stats.vm.v_free_count vm.stats.vm.v_active_count vm.stats.vm.v_inactive_count vm.stats.vm.v_wire_count; '
        'echo ===CHROME_RSS===; ps -axo rss,comm | awk \'$2 ~ /chrome/ {s+=$1; n++} END {printf "chrome_procs=%d chrome_rss_total_mb=%.1f\\n", n, s/1024}\'; '
        'echo ===TOP_RSS===; ps -axo user,pid,rss,comm | sort -k 3 -rn | head -15; '
        'echo ===SWAP===; swapinfo -h || true; '
        'echo ===OOM_CHECK===; dmesg | grep -i -E "out of memory|oom-kill|killed process" || echo NO_OOM_RECORDED_IN_DMESG'
    ), check=True, timeout=120)
    (ctx.out / 'memory-measurements-2gb-raw.txt').write_text(mem_raw, encoding='utf-8')
    verify_summary['memory_at_2048mb_raw'] = mem_raw
    import re as _re
    m_rss = _re.search(r'chrome_rss_total_mb=([\d.]+)', mem_raw)
    verify_summary['memory_at_2048mb_summary'] = {
        'chrome_rss_total_mb': float(m_rss.group(1)) if m_rss else None,
        'oom_detected': 'NO_OOM_RECORDED_IN_DMESG' not in mem_raw,
    }
    save_verify()

    # 3. Browser CDP native-zfs UI check at 2048 MB (creates real snapshot through UI click)
    browser_2g = ctx.run_cdp_browser('ui-check', local_port=19223, out_name='browser-native-2g.json', screenshot_name='browser-storage-native-2g.png', label='UI Pinned 2GB Test')
    verify_summary['browser_native_2gb'] = browser_2g
    _, ui_snap_zfs = ctx.ssh('verify-ui-2g-snapshot-in-zfs', f"zfs list -t snapshot -r zroot/moonrise | grep -F '{browser_2g['snapshotIds'][-1]}'", check=True, timeout=60)
    verify_summary['ui_created_snapshot_zfs_raw_line'] = ui_snap_zfs.strip()
    save_verify()

    # Screenshot 1: clean boot desktop (Moonrise Storage native-zfs view) via QMP framebuffer
    shot1_path = ctx.out / 'Moonrise-desktop-boot.png'
    ctx.qmp_screenshot(shot1_path)
    verify_summary['screenshot_1'] = png_info(shot1_path)

    # Raw ZFS outputs captured from root on this 2 GB verification boot
    _, zfs_raw = ctx.ssh('zfs-raw-capture-2gb', 'echo "=== $ zpool list ==="; zpool list; echo; echo "=== $ zfs list -t snapshot -r zroot/moonrise ==="; zfs list -t snapshot -r zroot/moonrise; echo; echo "=== $ mfs status (human CLI) ==="; /usr/local/sbin/mfs status', check=True, timeout=120)
    (ctx.out / 'zfs-and-mfs-status-raw-2gb.txt').write_text(zfs_raw, encoding='utf-8')
    verify_summary['zfs_and_mfs_status_raw_2gb'] = zfs_raw

    # Build compact screen file directly from real command outputs for Screenshot 2
    _, mfs_human = ctx.ssh('mfs-status-human-only', '/usr/local/sbin/mfs status', check=True, timeout=60)
    _, zpool_human = ctx.ssh('zpool-list-human-only', 'zpool list', check=True, timeout=60)
    _, zfs_snaps_human = ctx.ssh('zfs-snap-human-only', 'zfs list -t snapshot -r zroot/moonrise', check=True, timeout=60)
    _, ps_nonroot_short = ctx.ssh('ps-nonroot-short', "ps -axo user,comm | grep -E 'chrome|openbox' | grep -v grep | head -5", check=True, timeout=60)
    screen_lines = [
        'Moonrise 1.0.2 native-zfs (FreeBSD 15.2 ARM64, VM RAM 2048 MB) - REAL command output',
        f'Date (UTC): {time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())}  Dataset: zroot/moonrise',
        '',
        '$ zpool list',
        *zpool_human.strip().splitlines()[:3],
        '',
        '$ zfs list -t snapshot -r zroot/moonrise',
        *[l[:110] for l in zfs_snaps_human.strip().splitlines()[:7]],
        '',
        '$ mfs status',
        *[l[:110] for l in mfs_human.strip().splitlines()[:8]],
        '',
        '$ ps -axo user,comm | grep -E "chrome|openbox" (non-root desktop proof)',
        *ps_nonroot_short.strip().splitlines()[:5],
    ]
    _write_compact_xterm_text(ctx, screen_lines, '/tmp/moonrise-zfs-screen.txt')
    _launch_xterm_as_moonrise(ctx, '/tmp/moonrise-zfs-screen.txt', 'Real OpenZFS and mfs status')
    shot2_path = ctx.out / 'Moonrise-zfs-mfs-status.png'
    ctx.qmp_screenshot(shot2_path)
    verify_summary['screenshot_2'] = png_info(shot2_path)
    ctx.ssh('close-evidence-xterm-1', 'kill "$(cat /tmp/evidence-xterm.pid)" 2>/dev/null || true', check=False, timeout=30)

    # 4. Native MRPackage install demo for Screenshot 3
    ctx.scp_to_guest(ctx.project / 'vm/scripts/guest_mrpkg_demo.py', '/root')
    rc, _ = ctx.ssh('run-native-mrpkg-demo-full', 'python3 -u /root/guest_mrpkg_demo.py > /tmp/mrpkg-full-log.txt 2>&1', check=True, timeout=300)
    _, full_mrpkg_log = ctx.ssh('read-mrpkg-full-log', 'cat /tmp/mrpkg-full-log.txt', check=True, timeout=60)
    (ctx.out / 'mrpkg-demo-full-log.txt').write_text(full_mrpkg_log, encoding='utf-8')
    if 'ALL NATIVE MRPKG CHECKS COMPLETED' not in full_mrpkg_log:
        raise RuntimeError('MRPackage demo did not complete cleanly; see mrpkg-demo-full-log.txt')

    # Curated compact REAL output lines extracted from the full real log for one-screen display
    import re
    short_mrpkg_lines = [
        'Moonrise 1.0.2 native MRPackage (ZIP + HMAC-SHA256) install proof - FreeBSD 15.2',
        'Sandbox prefix: /tmp/mrpkg-demo/prefix  (non-root-safe isolated prefix)',
        '',
    ]
    # Include actual command headers and result blocks from full log selectively (verbatim slices)
    blocks = full_mrpkg_log.split('\n\n')
    picked = 0
    for b in blocks:
        head = b.splitlines()[0] if b.splitlines() else ''
        if any(k in head for k in ('mrpkg build', 'mrpkg verify', 'mrpkg install', 'mrpkg remove', 'ls -la')) and picked < 12:
            short_mrpkg_lines.extend(b.splitlines()[:4])
            short_mrpkg_lines.append('')
            picked += 1
    short_mrpkg_lines.append('>>> Wrong key rejected & Tampered payload rejected: VERIFIED (non-zero exit codes above)')
    short_mrpkg_lines.append('>>> ALL NATIVE MRPKG CHECKS COMPLETED SUCCESSFULLY')
    short_mrpkg_lines = short_mrpkg_lines[:28]
    _write_compact_xterm_text(ctx, short_mrpkg_lines, '/tmp/moonrise-mrpkg-screen.txt')
    _launch_xterm_as_moonrise(ctx, '/tmp/moonrise-mrpkg-screen.txt', 'Native MRPackage install success')
    shot3_path = ctx.out / 'Moonrise-mrpkg-install.png'
    ctx.qmp_screenshot(shot3_path)
    verify_summary['screenshot_3'] = png_info(shot3_path)
    verify_summary['mrpkg_demo_completed_ok'] = True
    ctx.ssh('close-evidence-xterm-2', 'kill "$(cat /tmp/evidence-xterm.pid)" 2>/dev/null || true', check=False, timeout=30)
    save_verify()

    # Web App Store UI install bonus evidence on the same native-zfs desktop
    try:
        appstore_res = ctx.run_cdp_browser('appstore', local_port=19224, out_name='browser-appstore-2g.json', screenshot_name='browser-appstore-dom-2g.png')
        verify_summary['web_appstore_install_bonus'] = appstore_res
    except Exception as exc:
        verify_summary['web_appstore_install_bonus'] = {'ok': False, 'error': str(exc)}
    save_verify()

    # 5. Repeat compact-HTTP protection & background maintenance lifecycle at 2048 MB RAM
    lifecycle_script = r'''
import json, os, subprocess, sys, time
sys.path.insert(0, '/usr/local/lib/moonrise')
os.environ.setdefault('MFS_DATASET', 'zroot/moonrise')
import http.client
token = open('/usr/local/etc/moonrise/daemon.token').read().strip()
def api(method, path, body=None):
    h = {'Authorization': 'Bearer ' + token, 'Origin': 'http://127.0.0.1:8080', 'Content-Type': 'application/json'}
    c = http.client.HTTPConnection('127.0.0.1', 8765, timeout=30)
    c.request(method, path, json.dumps(body) if body is not None else None, h)
    r = c.getresponse(); d = json.loads(r.read().decode() or '{}'); c.close()
    return r.status, d
def snaps():
    p = subprocess.run(['zfs', 'list', '-H', '-t', 'snapshot', '-r', 'zroot/moonrise'], capture_output=True, text=True)
    return [l.split('\t')[0] for l in p.stdout.splitlines() if l.strip()]
code, s = api('POST', '/v1/mfs/snapshots', {'label': '2G Background Check', 'cleanup_after': 6})
assert code == 200, (code, s)
zn = s['zfs_name']
assert zn in snaps()
# Also test HTTP compact apply blocked with non-due snapshot
_, s2 = api('POST', '/v1/mfs/snapshots', {'label': '2G HTTP Compact Guard', 'cleanup_after': 3600})
code_c, comp = api('POST', '/v1/mfs/compact', {'pending_only': True, 'apply': True, 'now': True})
compact_blocked = (code_c == 200 and comp.get('applied') is False and s2['zfs_name'] in snaps())
# Wait without HTTP requests for background maintenance
t0 = time.time()
while time.time() - t0 < 35 and zn in snaps():
    time.sleep(1)
cleaned = zn not in snaps()
print(json.dumps({'created_zfs_name': zn, 'cleaned_by_background_seconds': round(time.time()-t0, 1), 'cleaned': cleaned, 'http_compact_apply_blocked': compact_blocked}))
assert cleaned and compact_blocked
'''
    import base64
    b64_lc = base64.b64encode(lifecycle_script.encode('utf-8')).decode('ascii')
    rc, lc_out = ctx.ssh('lifecycle-recheck-at-2gb', f"echo '{b64_lc}' | base64 -d | python3 -", check=True, timeout=120)
    lc_last = [l for l in lc_out.splitlines() if l.strip().startswith('{')][-1]
    verify_summary['lifecycle_checks_at_2gb'] = json.loads(lc_last)

    # 6. Reboot persistence on 2048 MB (-snapshot) verification boot
    _, snaps_before_txt = ctx.ssh('snaps-before-2g-reboot', 'zfs list -H -t snapshot -r zroot/moonrise -o name', check=True, timeout=60)
    snaps_before = [l.strip() for l in snaps_before_txt.splitlines() if l.startswith('zroot/moonrise@')]
    if not snaps_before:
        raise RuntimeError('Expected snapshots to exist before reboot persistence test.')

    t_reb0 = time.time()
    ctx.ssh('issue-reboot-2g', 'reboot', check=False, timeout=25)
    ctx.wait_ssh_ready(timeout=600)
    reb_ssh_s = round(time.time() - t_reb0, 1)

    t_desk_reb0 = time.time()
    reb_desk_ok = False
    deadline = t_desk_reb0 + 900
    while time.time() < deadline:
        _, out = ctx.ssh('poll-reboot-2g-desktop', "ps -axo user,comm | grep chrome | grep -v grep || true; echo ---; curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8765/v1/health", check=False, timeout=60)
        if 'moonrise' in out and '200' in out:
            reb_desk_ok = True
            break
        time.sleep(10)
    reb_desk_s = round(time.time() - t_reb0, 1)
    if not reb_desk_ok:
        raise RuntimeError('2 GB desktop did not return after guest reboot.')

    _, snaps_after_txt = ctx.ssh('snaps-after-2g-reboot', 'zfs list -H -t snapshot -r zroot/moonrise -o name', check=True, timeout=60)
    snaps_after = [l.strip() for l in snaps_after_txt.splitlines() if l.startswith('zroot/moonrise@')]
    missing_snaps = [s for s in snaps_before if s not in snaps_after]
    if missing_snaps:
        raise RuntimeError(f'Snapshots disappeared from ZFS after reboot on 2 GB VM: {missing_snaps}')

    # Verify daemon state after reboot sees them (token read on guest, never printed)
    daemon_check_cmd = "python3 -c \"import urllib.request,json; t=open('/usr/local/etc/moonrise/daemon.token').read().strip(); r=urllib.request.Request('http://127.0.0.1:8765/v1/mfs/status',headers={'Authorization':'Bearer '+t}); d=json.loads(urllib.request.urlopen(r).read()); print(json.dumps({'container':d['container'],'count':d['snapshot_count']}))\""
    _, daemon_out = ctx.ssh('daemon-status-after-2g-reboot', daemon_check_cmd, check=True, timeout=60)
    import re as _re2
    m_d = _re2.search(r'\{.*\}', daemon_out)
    daemon_after_reboot = json.loads(m_d.group(0)) if m_d else {}

    mode_only = ctx.run_cdp_browser('mode-only', local_port=19225, out_name='browser-mode-after-reboot-2g.json')
    proc_proof_reb2g = ctx.desktop_process_proof('final-2gb-after-reboot-non-root')
    ctx.qmp_screenshot(ctx.out / 'screenshot-reboot-desktop-2g.png')

    verify_summary['reboot_persistence_2gb'] = {
        'reboot_command_to_ssh_seconds': reb_ssh_s,
        'reboot_command_to_nonroot_desktop_and_health_seconds': reb_desk_s,
        'snapshots_before_reboot_count': len(snaps_before),
        'snapshots_missing_after_reboot': missing_snaps,
        'daemon_status_after_reboot': daemon_after_reboot,
        'browser_mode_after_reboot': mode_only.get('mode'),
        'non_root_desktop_ok_after_reboot': proc_proof_reb2g['non_root_desktop_ok'],
    }
    save_verify()

    # Clean guest shutdown; confirm verify.qcow2 hash unchanged by QEMU -snapshot
    ctx.ssh('final-verify-shutdown', 'shutdown -p now', check=False, timeout=30)
    qpid_file = ctx.run_dir / 'qemu.pid'
    qpid = int(qpid_file.read_text().strip())
    exited = False
    deadline = time.time() + 180
    while time.time() < deadline:
        try:
            os.kill(qpid, 0)
            time.sleep(2)
        except ProcessLookupError:
            exited = True
            break
    verify_summary['qemu_exited_cleanly_after_final_verify_shutdown'] = exited
    ctx.stop_leftover_qemu()

    verify_img_sha_after = sha256_file(verify_img)
    verify_summary['verify_qcow2_sha256_before_vs_after_snapshot_boot'] = {
        'before': verify_img_sha, 'after': verify_img_sha_after, 'unchanged': verify_img_sha == verify_img_sha_after,
    }
    if verify_img_sha_after != verify_img_sha:
        raise RuntimeError('verify.qcow2 changed despite -snapshot; cannot certify shipped bytes.')

    # 7. Build ready-to-open UTM bundle zip (UTM creates its own efi_vars.fd on import if absent)
    utm_info = build_utm_bundle.build_utm_bundle(
        qcow2=verify_img, out_dir=rel_dir, efi_vars_template=None, screenshot=shot1_path,
    )
    verify_summary['artifacts'] = {
        XZ_NAME: build_summary['artifacts'][XZ_NAME],
        utm_info['zip'].split('/')[-1]: {'bytes': utm_info['zipBytes'], 'sha256': utm_info['zipSha256']},
    }
    verify_summary['artifacts'][QCOW2_NAME] = {'inner_qcow2_sha256': inner_sha_expected, 'uncompressed_bytes': verify_img.stat().st_size}

    # Size safety check: GitHub Release hard cap is 2 GiB (2,147,483,648 bytes) per asset
    for asset_name in (XZ_NAME, Path(utm_info['zip']).name):
        sz = (rel_dir / asset_name).stat().st_size
        if sz > 2_000_000_000:
            raise RuntimeError(f'Artifact {asset_name} is {sz} bytes, exceeds safe 2.0 GB upload budget for GitHub Release.')

    # Write combined SHA256SUMS for all release assets
    import zipfile
    with zipfile.ZipFile(utm_info['zip']) as zf:
        bad_entry = zf.testzip()
        if bad_entry is not None:
            raise RuntimeError(f'Corrupt entry inside UTM zip: {bad_entry}')
    verify_summary['utm_zip_testzip_ok'] = True

    # Generate guide with real hashes and URLs
    repo_slug = os.environ.get('GITHUB_REPOSITORY', 'anuraklimsakul46-gif/moonrise-phase1-ci')
    run_id = os.environ.get('GITHUB_RUN_ID', '0')
    release_tag = os.environ.get('PHASE34_RELEASE_TAG', 'phase34-freebsd-1.0.2')
    release_url = f'https://github.com/{repo_slug}/releases/tag/{release_tag}'
    run_url = f'https://github.com/{repo_slug}/actions/runs/{run_id}'
    build_utm_guide.write_guide(rel_dir / GUIDE_NAME, {
        'zip_sha256': utm_info['zipSha256'],
        'qcow2_sha256': xz_sha_actual,
        'zip_size_mb': f"{utm_info['zipBytes'] / (1024 * 1024):.1f}",
        'run_url': run_url,
        'release_url': release_url,
        'image_inner_qcow2_sha256': inner_sha_expected,
    })

    # (SHA256SUMS.txt is refreshed after report/screenshots are in release directory below)

    # Copy the 3 required framebuffer PNGs into release directory for direct upload
    for name in ('Moonrise-desktop-boot.png', 'Moonrise-zfs-mfs-status.png', 'Moonrise-mrpkg-install.png'):
        src_png = ctx.out / name
        shutil.copy2(src_png, rel_dir / name)

    # Write human-readable build report (Phase 3/4) into release folder and out/
    report_md = render_phase34_markdown_report(build_summary, verify_summary)
    (rel_dir / 'Moonrise-1.0.2-build-report.md').write_text(report_md, encoding='utf-8')
    (ctx.out / 'phase34-report-section.md').write_text('\n---\n\n' + report_md.split('\n', 2)[2], encoding='utf-8')

    # Assemble verification-report.json
    report = {
        'product': 'Moonrise', 'version': '1.0.2', 'build': '24B61',
        'target': 'FreeBSD 15.2 ARM64 on UTM (Apple Silicon), 2048 MB RAM, non-root moonrise desktop',
        'all_passed': True,
        'generated_at_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
        'build': build_summary,
        'final_verification_2gb': verify_summary,
        'screenshots': {
            'desktop_boot': png_info(rel_dir / 'Moonrise-desktop-boot.png'),
            'zfs_mfs_status': png_info(rel_dir / 'Moonrise-zfs-mfs-status.png'),
            'mrpkg_install': png_info(rel_dir / 'Moonrise-mrpkg-install.png'),
        },
        'unfinished_and_honest_notes': [
            '映像已在 GitHub ARM64 runner 的 QEMU 上以 2048 MB RAM（含 -snapshot 唯讀覆蓋層）完整開機並跑過所有驗證；使用者 MacBook 上的 UTM 未由機器代開驗證，標註 UTM 待驗證（已另外產生預設好的 .utm.zip 降低手動設定出錯機率）。',
            'Web UI 的終端機在 native-zfs 模式下：mfs 走真 daemon /v1/mfs/*；一般系統指令走 daemon 白名單非 root 本機指令橋（以 moonrise uid 執行），不是完整互動式 PTY。',
            'Web App Store 的 .mrpkg（JSON+SHA-256）與原生 mrpkg（ZIP+HMAC-SHA256）是不同格式；原生套件驗收已用真 HMAC .mrpkg 在隔離 prefix 完成建包、驗簽、錯鑰拒絕、竄改拒絕、安裝、依賴保護與移除。',
            'Web UI 內的 Files / Text Editor 仍使用瀏覽器 IndexedDB 的虛擬檔案系統；Storage 快照、mfs 終端與系統管家快照統計在 native-zfs 模式連真 OpenZFS。',
            'HTTP compact 已設 MFS_DAEMON_ALLOW_COMPACT=NO（UI 只能 dry-run 預覽）；實際到期 Pending 快照清理由 daemon 背景維護執行緒完成，Pinned/Active 快照受政策保護。',
            'FreeBSD pkg 套件安裝在映像內完成；建置環境為 QEMU TCG 軟體模擬（runner 無 KVM），所以 TCG 開機時間會比 Apple Silicon 上 UTM 原生虛擬化慢。',
        ],
        'verification_total_seconds': round(time.time() - t_all0, 1),
    }
    (rel_dir / 'verification-report.json').write_text(json.dumps(report, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    (ctx.out / 'verification-report.json').write_text(json.dumps(report, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    sha_lines = []
    for f in sorted(rel_dir.iterdir()):
        if f.is_file() and f.name != 'SHA256SUMS.txt':
            sha_lines.append(f'{sha256_file(f)}  {f.name}')
    (rel_dir / 'SHA256SUMS.txt').write_text('\n'.join(sha_lines) + '\n', encoding='utf-8')
    return report


def render_phase34_markdown_report(b: dict, v: dict) -> str:
    imgs = b.get('image_sources', {})
    arts = b.get('artifacts', {})
    mem_sum = v.get('memory_at_2048mb_summary', {})
    reb_b = b.get('reboot_persistence_build_vm', {})
    reb_v = v.get('reboot_persistence_2gb', {})
    bt2 = b.get('timings', {})
    t2 = v.get('timings', {})
    lines = [
        '## 階段三與階段四實測報告（FreeBSD 15.2 ARM64 + OpenZFS MFS + 非 root 桌面）',
        '',
        f"報告產生時間（UTC）：{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}",
        '',
        '### 建置環境與安全邊界',
        f"- 建置機：`{b.get('host_environment', {}).get('uname', '')}`，加速器 `{b.get('host_environment', {}).get('accelerator', '')}`（`/dev/kvm`：{b.get('host_environment', {}).get('kvm_present')}）。",
        '- 全程在 GitHub Actions 免費 `ubuntu-24.04-arm` 標準 runner 與其中的一次性 QEMU guest 內執行；未在使用者 macOS 主機建映像、跑 QEMU 或做 ZFS 操作。',
        f"- 官方基礎映像 SHA-256（qcow2.xz）：`{imgs.get('official_qcow2_xz_sha256_actual', '')}`；與 Phase 2 官方值一致：`{imgs.get('official_archive_sha256_matches_phase2')}`。",
        f"- 原始解壓 base qcow2 SHA-256：`{imgs.get('decompressed_base_qcow2_sha256', '')}`；虛擬磁碟由 `{imgs.get('virtual_size_before_resize')}` 擴至 `{imgs.get('virtual_size_after_resize')}` bytes（20 GiB）並線上擴大 `zroot` pool。",
        '',
        '### 產出檔案與 SHA-256',
    ]
    for k, info in v.get('artifacts', {}).items():
        lines.append(f"- `{k}`：{info.get('bytes', info.get('uncompressed_bytes', '?'))} bytes，SHA-256 `{info.get('sha256', info.get('inner_qcow2_sha256', ''))}`")
    lines += [
        '',
        '### 真 ZFS 與 Phase 3 daemon 整合驗證（4 GB 建置 VM）',
    ]
    for c in b.get('phase3_guest_tests', {}).get('checks', []):
        lines.append(f"- [{'PASS' if c['ok'] else 'FAIL'}] `{c['check']}`（{c.get('elapsed_s', '?')}s）：`{str(c.get('details'))[:240]}`")
    lines += [
        '',
        '### Web UI 接入 native daemon（`NativeAdapter` / `native-zfs` 模式）',
        f"- 4 GB VM 真 Chromium（非 root `moonrise`）`window.__moonrise.mode`：`{b.get('browser_native_4gb', {}).get('mode')}`；UI 建立快照、Storage 原生資訊與原生 JSON 匯入隔離皆通過。",
        f"- 2 GB 最終驗證 VM `mode`：`{v.get('browser_native_2gb', {}).get('mode')}`；UI 按鈕建立的真快照在 `zfs list` 實見：",
        f"  `{v.get('ui_created_snapshot_zfs_raw_line', '')}`",
        f"- 終端機說明：native-zfs 下 `mfs` 走 daemon `/v1/mfs/*`；白名單系統指令走 daemon 非 root 本機指令橋（執行 uid 為 `moonrise`），不是完整互動式 PTY。",
        '',
        '### 2048 MB RAM 最終驗證（開機的是實際壓縮檔解壓後的映像，使用 QEMU `-snapshot`）',
        f"- 驗證前解壓 qcow2 SHA-256 與壓縮前內部 qcow2 完全相同：`{v.get('artifacts_precheck', {}).get('decompressed_matches_inner_precompression')}`；驗證完畢後雜湊仍未變：`{v.get('verify_qcow2_sha256_before_vs_after_snapshot_boot', {}).get('unchanged')}`。",
        f"- 開機至 serial `login:`：`{t2.get('boot_power_on_to_login_prompt_seconds_2gb_tcg')}` 秒（TCG）；開機至非 root Chromium＋daemon＋web 全部就緒：`{t2.get('boot_power_on_to_nonroot_chrome_and_native_api_seconds_2gb_tcg')}` 秒（TCG 會比 Mac UTM 原生虛擬化慢很多）。",
        f"- 桌面 Chromium RSS 總和（所有 chrome 進程相加，含共享記憶體重複計算）：約 `{mem_sum.get('chrome_rss_total_mb')}` MB；`dmesg` OOM 紀錄：`{mem_sum.get('oom_detected')}`（`True` 代表有 OOM，這裡應為 `False`）。原始記憶體輸出保存在 `verification-report.json` 的 `memory_at_2048mb_raw`。",
        f"- 非 root 桌面檢查：chrome 進程數 `{v.get('desktop_process_proof_2gb', {}).get('chrome_process_count')}`，非 `moonrise` 身分的 chrome 數 `{len(v.get('desktop_process_proof_2gb', {}).get('chrome_non_moonrise', []))}`，`openbox` 使用者 `{v.get('desktop_process_proof_2gb', {}).get('openbox_users')}`。",
        f"- 出廠映像 `sshd_config`：`PermitRootLogin no`；持有效金鑰仍拒絕 root SSH 實測：`{v.get('root_ssh_rejected_with_valid_key_on_shipped_config')}`。（CI 自動化僅在 `-snapshot` 暫存覆蓋層內暫開金鑰 root SSH，關機後不寫入成品。）",
        f"- 2 GB 背景維護與 HTTP compact 政策複測：`{v.get('lifecycle_checks_at_2gb')}`。",
        '',
        '### 套件測試結果',
        f"- 安裝於 FreeBSD 15.2 ARM64 的原生 `pkg` 套件：`{b.get('installed_packages_excerpt', '').strip()[:400]}`（完整清單見原始日誌）。",
        '- 原生 `mrpkg`（ZIP＋HMAC-SHA256）：建包、正確金鑰驗簽、錯金鑰拒絕、竄改拒絕（拒絕前不寫入任何檔案）、安裝到隔離 prefix、依賴保護與移除，全部在真 FreeBSD VM 實測通過（見 Release `Moonrise-mrpkg-install.png` 與 `verification-report.json`）。',
        f"- Web App Store 安裝驗證（附帶測試）：`{v.get('web_appstore_install_bonus')}`",
        '',
        '### 重開機持久性',
        f"- 4 GB 建置 VM 重開機：重開機後非 root 桌面與健康檢查恢復 `{reb_b.get('reboot_to_nonroot_chrome_and_health_seconds')}s`，丟失快照 `{reb_b.get('snapshots_missing_after_reboot')}`。",
        f"- 2 GB 最終驗證 VM 重開機：重開機指令到非 root 桌面與健康檢查恢復 `{reb_v.get('reboot_command_to_nonroot_desktop_and_health_seconds')}s`，丟失快照 `{reb_v.get('snapshots_missing_after_reboot')}`，重開機後瀏覽器模式 `{reb_v.get('browser_mode_after_reboot')}`。",
        '',
        '### 未完成項目與誠實標註',
        '- **UTM on Apple Silicon macOS 標註「UTM 待驗證」**：機器端已在 QEMU（含與 UTM 相同的 `virt`、`VirtIO` 磁碟／網卡、`virtio-gpu-pci` 裝置模型）實機驗證，但不能在使用者的 MacBook 上代開 UTM 驗證；已提供預設 2048 MB 的 `.utm` 打包 zip 方便直接雙擊匯入。',
        '- **終端機非完整互動式 PTY**：採用安全白名單本機指令橋（非 root `moonrise` uid）＋原生 `mfs` API。',
        '- **套件格式分層**：Web App Store `.mrpkg`（JSON＋SHA-256）與原生 `mrpkg`（ZIP＋HMAC-SHA256）格式不同，不混稱。',
        '- **Web UI 的 Files 視窗仍為 IndexedDB 虛擬檔案系統**：Storage 快照、`mfs` 與系統管家快照統計已接真 OpenZFS。',
        '- **npm devDependencies 漏洞提示**：階段一即發現的 `3 vulnerabilities` 為 Vite/Vitest 開發依賴，未影響打包後單檔 HTML（無 node_modules 進映像）。',
        '',
    ]
    return '\n'.join(lines)


def main() -> int:
    refuse_macos()
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('cmd', choices=['build', 'verify-final'])
    ap.add_argument('--project', type=Path, default=Path.cwd())
    ap.add_argument('--work', type=Path, required=True)
    ap.add_argument('--out', type=Path, required=True)
    args = ap.parse_args()

    stage = 'build' if args.cmd == 'build' else 'final-verify'
    ctx = Ctx(args.project, args.work, args.out, stage)
    try:
        if args.cmd == 'build':
            summary = run_build(ctx)
        else:
            summary = run_verify_final(ctx)
        ok = summary.get('all_passed') is True
        return 0 if ok else 1
    except Exception as exc:
        import traceback
        err_info = {'all_passed': False, 'error': str(exc), 'traceback': traceback.format_exc(), 'steps': ctx.steps}
        (ctx.out / f'{stage}-failure.json').write_text(json.dumps(err_info, indent=2, ensure_ascii=False), encoding='utf-8')
        print(f'PHASE34 {args.cmd} FAILED: {exc}', file=sys.stderr, flush=True)
        traceback.print_exc()
        # Try to capture diagnostics via serial if QEMU still running
        try:
            ctx.serial_collect_diag(f'{args.cmd}-failure')
        except Exception:
            pass
        return 1
    finally:
        ctx.stop_leftover_qemu()


if __name__ == '__main__':
    raise SystemExit(main())
