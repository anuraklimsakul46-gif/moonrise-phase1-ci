#!/usr/bin/env python3
"""Run INSIDE FreeBSD VM to produce clean, real native mrpkg evidence for the X11 screenshot.

Writes human-readable command + real output to stdout. Never uses fake output.
"""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile


def run(argv: list[str]) -> tuple[int, str]:
    p = subprocess.run(argv, capture_output=True, text=True, timeout=120)
    out = (p.stdout or '') + (p.stderr or '')
    print(f"$ {' '.join(argv)}\n{out.rstrip()}\n[exit {p.returncode}]\n", flush=True)
    return p.returncode, out


def main() -> int:
    print('=== Moonrise 1.0.2 native MRPackage (ZIP + HMAC-SHA256) on FreeBSD 15.2 ===', flush=True)
    import subprocess as sp
    print(sp.run(['freebsd-version'], capture_output=True, text=True).stdout.strip(), flush=True)
    base = Path('/tmp/mrpkg-demo')
    if base.exists():
        shutil.rmtree(base)
    (base / 'payload' / 'Contents').mkdir(parents=True)
    manifest = {
        'id': 'moonrise-hello', 'name': 'MoonriseHello', 'version': '1.0.0',
        'publisher': 'Moonshot AI', 'architecture': 'arm64',
    }
    (base / 'manifest.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    (base / 'payload' / 'Contents' / 'Hello.txt').write_text('Native MRPackage verified on FreeBSD 15.2 ARM64\n', encoding='utf-8')
    key = base / 'dev.key'
    bad_key = base / 'wrong.key'

    rc, _ = run(['/usr/local/sbin/mrpkg', 'generate-key', str(key)])
    assert rc == 0
    rc, _ = run(['/usr/local/sbin/mrpkg', 'generate-key', str(bad_key)])
    assert rc == 0

    pkg_path = base / 'MoonriseHello-1.0.0.mrpkg'
    rc, _ = run(['/usr/local/sbin/mrpkg', 'build', '--manifest', str(base / 'manifest.json'),
                 '--payload', str(base / 'payload'), '--output', str(pkg_path), '--key', str(key)])
    assert rc == 0

    rc, _ = run(['/usr/local/sbin/mrpkg', 'verify', str(pkg_path), '--key', str(key)])
    assert rc == 0

    rc, wrong_out = run(['/usr/local/sbin/mrpkg', 'verify', str(pkg_path), '--key', str(bad_key)])
    assert rc != 0, 'wrong key must fail'
    print('>>> Wrong key correctly rejected (non-zero exit).\n', flush=True)

    bad_zip = base / 'tampered.mrpkg'
    with zipfile.ZipFile(pkg_path) as src, zipfile.ZipFile(bad_zip, 'w') as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename.startswith('payload/'):
                data = b'TAMPERED PAYLOAD'
            dst.writestr(info, data)
    prefix = base / 'prefix'
    rc, _ = run(['/usr/local/sbin/mrpkg', 'install', str(bad_zip), '--prefix', str(prefix), '--key', str(key)])
    assert rc != 0, 'tampered package install must fail'
    print('>>> Tampered payload correctly rejected before writing files.\n', flush=True)

    rc, _ = run(['/usr/local/sbin/mrpkg', 'install', str(pkg_path), '--prefix', str(prefix), '--key', str(key)])
    assert rc == 0
    run(['ls', '-la', str(prefix / 'Applications' / 'MoonriseHello.app' / 'Contents')])
    run(['cat', str(prefix / 'Applications' / 'MoonriseHello.app' / 'Contents' / 'Hello.txt')])

    # Second dependent package to demonstrate dependency protection
    dep_manifest = {
        'id': 'moonrise-editor', 'name': 'MoonriseEditor', 'version': '1.0.0',
        'publisher': 'Moonshot AI', 'architecture': 'arm64',
        'dependencies': {'moonrise-hello': '>=1.0.0'},
    }
    (base / 'editor.json').write_text(json.dumps(dep_manifest), encoding='utf-8')
    (base / 'editor-payload' / 'Contents').mkdir(parents=True, exist_ok=True)
    (base / 'editor-payload' / 'Contents' / 'Editor.txt').write_text('Editor depends on MoonriseHello\n', encoding='utf-8')
    editor_pkg = base / 'MoonriseEditor.mrpkg'
    run(['/usr/local/sbin/mrpkg', 'build', '--manifest', str(base / 'editor.json'),
         '--payload', str(base / 'editor-payload'), '--output', str(editor_pkg), '--key', str(key)])
    run(['/usr/local/sbin/mrpkg', 'install', str(editor_pkg), '--prefix', str(prefix), '--key', str(key)])
    rc, _ = run(['/usr/local/sbin/mrpkg', 'remove', 'moonrise-hello', '--prefix', str(prefix)])
    assert rc != 0, 'removing required dependency must fail'
    print('>>> Dependency protection works: MoonriseHello kept while MoonriseEditor needs it.\n', flush=True)

    run(['/usr/local/sbin/mrpkg', 'remove', 'moonrise-editor', '--prefix', str(prefix)])
    run(['/usr/local/sbin/mrpkg', 'remove', 'moonrise-hello', '--prefix', str(prefix)])
    print('=== ALL NATIVE MRPKG CHECKS COMPLETED (real CLI outputs above) ===', flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
