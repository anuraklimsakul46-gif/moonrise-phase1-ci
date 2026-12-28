#!/usr/bin/env python3
from pathlib import Path
import json, re, subprocess, sys, unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'native'))

errors = []
def check(cond, message):
    if not cond: errors.append(message)

config = json.loads((ROOT / 'vm/config/moonrise-vm.json').read_text())
check(config['freebsd_release'] == '15.2' and config['target_arch'] == 'arm64', 'VM target config mismatch')
check(config['freebsd_release'] in (ROOT / 'HANDOFF_PROMPT.md').read_text(), 'Prompt release mismatch')
for script in (ROOT / 'vm/scripts').glob('*.sh'):
    proc = subprocess.run(['bash', '-n', str(script)], capture_output=True, text=True)
    check(proc.returncode == 0, f'Shell syntax error: {script}: {proc.stderr}')
html = (ROOT / 'release/Moonrise-1.0.2-雙擊可用.html').read_text()
check(not re.findall(r'<script[^>]+src=', html), 'Offline release still references external JS')
check('Moonrise' in html and len(html) > 50000, 'Offline release incomplete')
for bad in ROOT.rglob('node_modules'):
    check(False, f'node_modules must not be packaged: {bad}')
for bad in ROOT.rglob('*.key'):
    check(False, f'Private key accidentally packaged: {bad}')
for required in ['HANDOFF_PROMPT.md', 'native/pyproject.toml', 'native/moonrise_core/mfs.py', 'native/moonrise_core/mrpkg.py',
                 'native/moonrise_core/daemon.py', 'web/src/core/nativeBridge.ts', 'vm/scripts/download-base.sh']:
    check((ROOT / required).is_file(), f'Missing {required}')

suite = unittest.defaultTestLoader.discover(str(ROOT / 'native/tests'))
result = unittest.TextTestRunner(verbosity=1).run(suite)
check(result.wasSuccessful(), 'Native unittest suite failed')
if errors:
    print('\n'.join(errors), file=sys.stderr); sys.exit(1)
print('Repository validation passed; native tests run:', result.testsRun)
