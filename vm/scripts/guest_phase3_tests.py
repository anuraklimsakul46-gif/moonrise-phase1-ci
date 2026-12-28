#!/usr/bin/env python3
"""Run INSIDE the FreeBSD VM guest (as root) for Phase 3 real-daemon integration tests.

Never prints or writes the daemon bearer token into output files.
"""
from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import pwd
import signal
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request
import zipfile

sys.path.insert(0, '/usr/local/lib/moonrise')
from moonrise_core import mrpkg  # noqa: E402

DATASET = os.environ.get('MFS_DATASET', 'zroot/moonrise')
TOKEN = Path('/usr/local/etc/moonrise/daemon.token').read_text(encoding='utf-8').strip()
OUT_DIR = Path('/root/phase34-results')
OUT_DIR.mkdir(parents=True, exist_ok=True)
ORIGIN = 'http://127.0.0.1:8080'

results = []
PINNED_ZNAMES: list[str] = []


def record(name: str, ok: bool, details: object = None, elapsed_s: float | None = None):
    entry = {'check': name, 'ok': bool(ok), 'details': details}
    if elapsed_s is not None:
        entry['elapsed_s'] = round(elapsed_s, 2)
    results.append(entry)
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {str(details)[:400]}", flush=True)


def run_check(name: str):
    def deco(fn):
        t0 = time.time()
        try:
            detail = fn()
            record(name, True, detail, time.time() - t0)
        except Exception as exc:
            record(name, False, {'error': str(exc), 'trace': traceback.format_exc(limit=4)}, time.time() - t0)
    return deco


def api(method: str, path: str, body: dict | None = None, token: str | None = TOKEN,
        origin: str | None = ORIGIN) -> tuple[int, dict | list]:
    headers = {'Content-Type': 'application/json'}
    if token is not None:
        headers['Authorization'] = f'Bearer {token}'
    if origin is not None:
        headers['Origin'] = origin
    conn = http.client.HTTPConnection('127.0.0.1', 8765, timeout=30)
    conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers)
    resp = conn.getresponse()
    raw = resp.read()
    code = resp.status
    conn.close()
    try:
        data = json.loads(raw.decode('utf-8')) if raw else {}
    except ValueError:
        data = {'raw': raw.decode('utf-8', 'replace')}
    return code, data


def zfs_snapshot_names() -> list[str]:
    p = subprocess.run(['zfs', 'list', '-H', '-t', 'snapshot', '-r', DATASET], capture_output=True, text=True)
    return [line.split('\t')[0] for line in p.stdout.splitlines() if line.strip()]


def cmd_text(argv: list[str]) -> str:
    p = subprocess.run(argv, capture_output=True, text=True, timeout=120)
    return f"$ {' '.join(argv)} (rc={p.returncode})\n{p.stdout}\n{p.stderr}"


@run_check('01-daemon-auth-origin-and-health')
def _():
    code, health = api('GET', '/v1/health', token=None, origin=None)
    assert code == 200 and health.get('ok') and health.get('mode') == 'native-zfs', (code, health)
    assert api('GET', '/v1/mfs/status', token=None)[0] == 401
    assert api('GET', '/v1/mfs/status', token='wrong-token-123456789012345')[0] == 401
    assert api('GET', '/v1/mfs/status', origin='http://evil.example')[0] == 401
    assert api('GET', '/v1/mfs/status', origin='null')[0] == 401
    assert api('OPTIONS', '/v1/mfs/status', origin='http://evil.example')[0] == 403
    code, st = api('GET', '/v1/mfs/status')
    assert code == 200 and st['container'] == DATASET, (code, st)
    # Local web config endpoint cross-site protection
    req = urllib.request.Request('http://127.0.0.1:8080/moonrise-vm-config.json', headers={'Origin': 'http://evil.example'})
    try:
        urllib.request.urlopen(req, timeout=10)
        raise AssertionError('cross-site config read was not refused')
    except urllib.error.HTTPError as err:
        assert err.code == 403
    return {'health': health, 'unauthorized_codes': [401, 401, 401, 401], 'status_container': st['container'], 'available_gb': st['available_gb']}


@run_check('02-real-zfs-create-and-pinned-protection-via-http')
def _():
    code, pinned = api('POST', '/v1/mfs/snapshots', {'label': 'CI Pinned Real ZFS', 'kind': 'manual', 'pinned': True})
    assert code == 200 and pinned['status'] == 'Pinned', (code, pinned)
    zname = pinned['zfs_name']
    PINNED_ZNAMES.append(zname)
    names = zfs_snapshot_names()
    assert zname in names, f'{zname} not visible in real zfs list: {names}'
    code2, _ = api('POST', '/v1/mfs/schedule-cleanup', {'id': zname, 'after': 0})
    assert code2 == 403, code2
    assert zname in zfs_snapshot_names()
    # Also verify mfs CLI sees it on same dataset
    cli_out = cmd_text(['/usr/local/sbin/mfs', '--json', 'list-snapshots'])
    (OUT_DIR / 'mfs-list-snapshots-after-create.txt').write_text(cli_out, encoding='utf-8')
    return {'pinned_zfs_name': zname, 'pinned_schedule_http_status': code2, 'zfs_names': names}


@run_check('03-background-maintenance-cleans-due-without-ui-or-http-poll')
def _():
    code, snap = api('POST', '/v1/mfs/snapshots', {'label': 'CI AutoClean Background', 'kind': 'manual', 'cleanup_after': 5})
    assert code == 200 and snap['status'] == 'Pending Cleanup', (code, snap)
    zname = snap['zfs_name']
    assert zname in zfs_snapshot_names()
    # Read-only GET right after creation (not due yet) must not delete it
    assert api('GET', '/v1/mfs/snapshots')[0] == 200
    assert zname in zfs_snapshot_names(), 'Read-only GET /v1/mfs/snapshots deleted a snapshot (side effect bug)'
    # Deliberately issue ZERO HTTP requests from now on; check deletion via raw zfs CLI only.
    t0 = time.time()
    deadline = t0 + 30
    while time.time() < deadline and zname in zfs_snapshot_names():
        time.sleep(0.5)
    elapsed = time.time() - t0
    names_after = zfs_snapshot_names()
    assert zname not in names_after, f'Background maintenance did not clean due snapshot without UI polling: still present after {elapsed:.1f}s'
    for pz in PINNED_ZNAMES:
        assert pz in names_after, f'Pinned snapshot {pz} was removed by background maintenance!'
    pinned_still = [n for n in names_after]
    (OUT_DIR / 'background-cleanup-zfs-after.txt').write_text(cmd_text(['zfs', 'list', '-t', 'snapshot', '-r', DATASET]), encoding='utf-8')
    return {'cleaned_zfs_name': zname, 'cleaned_within_seconds': round(elapsed, 2), 'remaining_snapshots_count': len(pinned_still), 'remaining_zfs_names': names_after}


@run_check('04-http-compact-apply-blocked-by-policy')
def _():
    _, snap = api('POST', '/v1/mfs/snapshots', {'label': 'CI HTTP Compact Guard', 'kind': 'manual', 'cleanup_after': 3600})
    zname = snap['zfs_name']
    code, res = api('POST', '/v1/mfs/compact', {'pending_only': True, 'apply': True, 'now': True})
    assert code == 200 and res.get('applied') is False, (code, res)
    assert zname in zfs_snapshot_names(), 'HTTP compact with apply:true deleted a snapshot despite policy!'
    # Dry-run preview reports count/reclaimable without deleting
    _, preview = api('POST', '/v1/mfs/compact', {'pending_only': True, 'apply': False})
    assert preview.get('applied') is False and zname in zfs_snapshot_names()
    return {'http_apply_requested_but_response_applied': res.get('applied'), 'preview_applied': preview.get('applied'), 'protected_snapshot_still_in_zfs': True, 'preview': preview}


@run_check('05-terminal-bridge-runs-as-nonroot-and-enforces-allowlist')
def _():
    expected_uid = str(pwd.getpwnam('moonrise').pw_uid)
    code, r1 = api('POST', '/v1/terminal/exec', {'argv': ['whoami']})
    assert code == 200 and r1['stdout'].strip() == 'moonrise' and r1['user'] == 'moonrise', (code, r1)
    code, r2 = api('POST', '/v1/terminal/exec', {'argv': ['id', '-u']})
    assert code == 200 and r2['stdout'].strip() == expected_uid, (code, r2, expected_uid)
    assert api('POST', '/v1/terminal/exec', {'argv': ['sh', '-c', 'id']})[0] == 403
    assert api('POST', '/v1/terminal/exec', {'argv': ['zfs', 'destroy', DATASET + '@nope']})[0] == 403
    code, r3 = api('POST', '/v1/terminal/exec', {'argv': ['zpool', 'list']})
    assert code == 200, (code, r3)
    return {'whoami_stdout': r1['stdout'].strip(), 'uid_stdout': r2['stdout'].strip(), 'expected_moonrise_uid': int(expected_uid), 'zpool_list_exit': r3['exitCode'], 'zpool_list_stdout': r3['stdout']}


@run_check('06-supervisor-restarts-killed-daemon-and-web')
def _():
    sup_path = Path('/usr/local/lib/moonrise/moonrise_core/supervisor.py')
    assert sup_path.is_file()
    # Daemon child restart
    old_pid = int(Path('/var/run/moonrise-daemon.pid').read_text().strip())
    os.kill(old_pid, signal.SIGKILL)
    t0 = time.time()
    new_pid = old_pid
    deadline = t0 + 25
    while time.time() < deadline:
        pf = Path('/var/run/moonrise-daemon.pid')
        if pf.exists():
            try:
                new_pid = int(pf.read_text().strip())
            except ValueError:
                pass
            code, _ = api('GET', '/v1/health', token=None, origin=None)
            if code == 200 and new_pid != old_pid:
                break
        time.sleep(0.4)
    assert new_pid != old_pid, 'daemon supervisor did not start a new daemon PID after SIGKILL'
    code, st = api('GET', '/v1/mfs/status')
    assert code == 200 and st['container'] == DATASET, 'restarted daemon lost valid token auth or state'

    # Web child restart
    old_wpid = int(Path('/var/run/moonrise-web.pid').read_text().strip())
    os.kill(old_wpid, signal.SIGKILL)
    deadline = time.time() + 25
    web_back = False
    while time.time() < deadline:
        try:
            with urllib.request.urlopen('http://127.0.0.1:8080/', timeout=3) as r:
                if r.status == 200:
                    web_back = True
                    break
        except Exception:
            pass
        time.sleep(0.4)
    assert web_back, 'web supervisor did not restart local web host after SIGKILL'
    return {'old_daemon_pid': old_pid, 'new_daemon_pid': new_pid, 'daemon_restart_seconds': round(time.time() - t0, 2), 'old_web_pid': old_wpid, 'web_restarted_ok': web_back}


@run_check('07-native-mrpkg-hmac-lifecycle-and-tamper-rejection-in-guest')
def _():
    base = Path('/var/tmp/mrpkg-phase34-test')
    if base.exists():
        import shutil
        shutil.rmtree(base)
    (base / 'payload' / 'Contents').mkdir(parents=True)
    manifest = {'id': 'moonrise-hello', 'name': 'MoonriseHello', 'version': '1.0.0', 'publisher': 'Moonshot AI', 'architecture': 'arm64'}
    (base / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
    (base / 'payload' / 'Contents' / 'Hello.txt').write_text('Moonrise native HMAC package on FreeBSD 15.2 ARM64\n', encoding='utf-8')
    key = mrpkg.generate_key(base / 'dev.key')
    wrong_key = mrpkg.generate_key(base / 'wrong.key')
    built = mrpkg.build_package(base / 'manifest.json', base / 'payload', base / 'moonrise-hello.mrpkg', key)
    inspected = mrpkg.inspect_package(built, key)
    assert inspected[0]['id'] == 'moonrise-hello'
    prefix = base / 'sandbox-prefix'
    # Wrong key rejected
    try:
        mrpkg.inspect_package(built, wrong_key)
        raise AssertionError('wrong key accepted')
    except ValueError:
        pass
    # Tampered zip rejected
    bad_zip = base / 'tampered.mrpkg'
    with zipfile.ZipFile(built) as src, zipfile.ZipFile(bad_zip, 'w') as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename.startswith('payload/'):
                data = b'EVIL TAMPER'
            dst.writestr(info, data)
    try:
        mrpkg.install_package(bad_zip, prefix, key)
        raise AssertionError('tampered package installed')
    except ValueError:
        pass
    assert not prefix.exists(), 'tampered install left files behind'
    # Clean install via CLI wrapper then uninstall
    p = subprocess.run(['/usr/local/sbin/mrpkg', 'install', str(built), '--prefix', str(prefix), '--key', str(key)], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    installed_file = prefix / 'Applications' / 'MoonriseHello.app' / 'Contents' / 'Hello.txt'
    assert installed_file.is_file(), installed_file
    p2 = subprocess.run(['/usr/local/sbin/mrpkg', 'remove', 'moonrise-hello', '--prefix', str(prefix)], capture_output=True, text=True)
    assert p2.returncode == 0, p2.stderr
    assert not installed_file.exists()
    # Keep evidence package but clean prefix for image hygiene
    return {'package_id': 'moonrise-hello', 'format': 'ZIP + HMAC-SHA256 (native mrpkg)', 'wrong_key_rejected': True, 'tampered_rejected': True, 'cli_install_rc': p.returncode, 'cli_remove_rc': p2.returncode, 'install_stdout': p.stdout.strip()}


@run_check('08-zpool-dataset-isolation-and-verify')
def _():
    zpool_raw = cmd_text(['zpool', 'list'])
    zfs_raw = cmd_text(['zfs', 'list'])
    zfs_snap_raw = cmd_text(['zfs', 'list', '-t', 'snapshot'])
    mfs_status_raw = cmd_text(['/usr/local/sbin/mfs', '--json', 'status'])
    (OUT_DIR / 'zpool-list.txt').write_text(zpool_raw, encoding='utf-8')
    (OUT_DIR / 'zfs-list.txt').write_text(zfs_raw, encoding='utf-8')
    (OUT_DIR / 'zfs-list-snapshots.txt').write_text(zfs_snap_raw, encoding='utf-8')
    (OUT_DIR / 'mfs-status-json.txt').write_text(mfs_status_raw, encoding='utf-8')
    assert 'zroot' in zpool_raw and 'zroot/moonrise' in zfs_raw
    code, ver = api('GET', '/v1/mfs/verify')
    assert code == 200 and ver.get('ok') is True, (code, ver)
    # Root pool zroot itself was never touched destructively (only dataset zroot/moonrise used for snapshots)
    return {'verify': ver, 'zpool_list_excerpt': zpool_raw.splitlines()[:6]}


def main() -> int:
    all_passed = all(r['ok'] for r in results) and len(results) >= 8
    summary = {'all_passed': all_passed, 'checks': results, 'checked_at_unix': time.time()}
    (OUT_DIR / 'phase3-guest-tests.json').write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding='utf-8')
    print(f"Phase 3 guest tests: {'ALL PASSED' if all_passed else 'FAILED'} ({sum(r['ok'] for r in results)}/{len(results)})", flush=True)
    return 0 if all_passed else 1


if __name__ == '__main__':
    raise SystemExit(main())
