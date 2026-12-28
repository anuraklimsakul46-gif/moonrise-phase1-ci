#!/usr/bin/env python3
"""Convert a Moonrise Web JSON state export into a safe, verifiable FreeBSD import plan.

Safety invariants:
- Virtual filesystem paths are mapped ONLY under <out>/staging/filesystem/... (never host /etc, /System, etc.).
- Every node is SHA-256 verified before planning or writing; traversal / backslash / control paths are rejected.
- Web .mrpkg packages are JSON+SHA-256 (nativeCompatible=false); native install needs ZIP+HMAC packages, so no native
  package install command is auto-generated.
- Snapshot replay uses operationIntents (not simulated GB numbers); seed snapshots are skipped by default and
  storage.compactPending steps are emitted as dry-run only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tempfile

FORMAT = 'moonrise-state-export'
PLAN_FORMAT = 'moonrise-import-plan'
SCHEMA_VERSION = 1
PACKAGE_FORMAT_WEB = 'web-json-sha256-mrpackage'
MAX_NODES = 20_000
MAX_TOTAL_BYTES = 32 * 1024 * 1024
DEFAULT_SEED_IDS = [
    'com.moonshot.mr.update.20261218-094104',
    'com.moonshot.mr.rescue.20261219-031000',
    'com.moonshot.mr.daily.20261228-061002',
]
INTENT_TYPES = {
    'snapshot.create', 'snapshot.scheduleCleanup', 'storage.compactPending',
    'package.install', 'package.remove',
}


class StateExportError(ValueError):
    pass


def safe_virtual_path(path: object) -> bool:
    if not isinstance(path, str) or not path.startswith('/') or '\\' in path:
        return False
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in path):
        return False
    if path == '/':
        return True
    parts = path[1:].split('/')
    if any(part in ('', '.', '..') for part in parts):
        return False
    return str(PurePosixPath(path)) == path


def validate_export(raw: object) -> dict:
    if not isinstance(raw, dict) or raw.get('format') != FORMAT:
        raise StateExportError('不是 moonrise-state-export 格式的 JSON。')
    if raw.get('schemaVersion') != SCHEMA_VERSION:
        raise StateExportError(f"不支援的 schemaVersion：{raw.get('schemaVersion')!r}")
    source = raw.get('source')
    if not isinstance(source, dict) or source.get('mode') != 'web-simulated':
        raise StateExportError('source.mode 必須是 web-simulated。')

    fs_block = raw.get('filesystem')
    if not isinstance(fs_block, dict) or not isinstance(fs_block.get('nodes'), list):
        raise StateExportError('缺少 filesystem.nodes 陣列。')
    nodes = fs_block['nodes']
    if len(nodes) > MAX_NODES:
        raise StateExportError(f'節點數 {len(nodes)} 超過上限 {MAX_NODES}。')
    seen: set[str] = set()
    total_bytes = 0
    for node in nodes:
        if not isinstance(node, dict):
            raise StateExportError('filesystem 節點必須是物件。')
        path = node.get('path')
        if not safe_virtual_path(path):
            raise StateExportError(f'不安全的虛擬路徑：{path!r}')
        if path in seen:
            raise StateExportError(f'重複的虛擬路徑：{path}')
        seen.add(path)
        ntype = node.get('type')
        if ntype not in ('file', 'directory'):
            raise StateExportError(f'未知節點類型：{ntype!r}')
        if path == '/' and ntype != 'directory':
            raise StateExportError('根路徑 / 必須是目錄。')
        content = node.get('content')
        if not isinstance(content, str):
            raise StateExportError(f'節點 {path} 的 content 必須是字串。')
        if ntype == 'directory' and content != '':
            raise StateExportError(f'目錄 {path} 不應含內容字串。')
        encoded = content.encode('utf-8')
        total_bytes += len(encoded)
        if total_bytes > MAX_TOTAL_BYTES:
            raise StateExportError('檔案內容總大小超過 32 MB 上限。')
        digest = node.get('sha256')
        if not isinstance(digest, str) or len(digest) != 64:
            raise StateExportError(f'節點 {path} 的 sha256 格式錯誤。')
        try:
            int(digest, 16)
        except ValueError as exc:
            raise StateExportError(f'節點 {path} 的 sha256 非十六進位字串。') from exc
        actual = hashlib.sha256(encoded).hexdigest()
        if actual != digest.lower():
            raise StateExportError(f'節點 {path} 的 SHA-256 校驗不符（內容可能被竄改）。')
        mode = node.get('mode', 0o755)
        if not isinstance(mode, int) or isinstance(mode, bool) or not (0 <= mode <= 0o7777):
            raise StateExportError(f'節點 {path} 的 mode 無效。')

    pkg_block = raw.get('packages')
    if (not isinstance(pkg_block, dict) or pkg_block.get('packageFormat') != PACKAGE_FORMAT_WEB
            or pkg_block.get('nativeCompatible') is not False or not isinstance(pkg_block.get('installed'), list)):
        raise StateExportError('packages 區塊格式、packageFormat 或 nativeCompatible 標記不符。')
    for item in pkg_block['installed']:
        if not isinstance(item, dict) or not isinstance(item.get('manifest'), dict):
            raise StateExportError('installed 套件項目格式錯誤。')
        if not safe_virtual_path(item.get('installPath')) or item.get('installPath') == '/':
            raise StateExportError(f"套件安裝路徑不安全：{item.get('installPath')!r}")

    mfs_block = raw.get('mfs')
    if not isinstance(mfs_block, dict) or not isinstance(mfs_block.get('snapshots'), list):
        raise StateExportError('缺少 mfs.snapshots 陣列。')

    intents = raw.get('operationIntents', [])
    if not isinstance(intents, list) or len(intents) > 5000:
        raise StateExportError('operationIntents 格式錯誤或超過 5000 筆。')
    for intent in intents:
        if not isinstance(intent, dict) or intent.get('type') not in INTENT_TYPES:
            raise StateExportError(f"未知的操作意圖：{intent!r}")
        if not isinstance(intent.get('at'), (int, float)) or isinstance(intent.get('at'), bool):
            raise StateExportError('操作意圖缺少有效的 at 時間戳。')
    return raw


def staging_rel_for_virtual(virtual_path: str) -> str:
    rel = virtual_path.lstrip('/')
    return f'filesystem/{rel}' if rel else 'filesystem'


def build_import_plan(raw: dict, mfs_bin: str = 'mfs', dataset: str | None = None,
                      include_seed_targets: bool = False) -> dict:
    validate_export(raw)
    mfs_block = raw['mfs']
    seed_ids = set(mfs_block.get('seedSnapshotIds') or DEFAULT_SEED_IDS) | set(DEFAULT_SEED_IDS)
    files_plan = []
    for node in raw['filesystem']['nodes']:
        files_plan.append({
            'virtualPath': node['path'],
            'type': node['type'],
            'stagingRelPath': staging_rel_for_virtual(node['path']),
            'mode': node.get('mode', 0o755),
            'readOnly': bool(node.get('readOnly', False)),
            'sha256': node.get('sha256', '').lower(),
            'bytes': len(node['content'].encode('utf-8')),
        })

    global_flags: list[str] = []
    if dataset:
        global_flags += ['--dataset', dataset]

    steps: list[dict] = []
    skipped: list[dict] = []
    created_step_by_local_id: dict[str, int] = {}

    def add_step(intent: dict, sub_argv: list[str], note: str, depends_on: int | None = None) -> int:
        step_index = len(steps)
        entry = {
            'step': step_index,
            'type': 'mfs',
            'intent': intent,
            'subArgv': sub_argv,
            'argv': [mfs_bin, *global_flags, *sub_argv],
            'note': note,
        }
        if depends_on is not None:
            entry['dependsOnStep'] = depends_on
            entry['snapshotRefFromStep'] = depends_on
        steps.append(entry)
        return step_index

    for intent in raw.get('operationIntents', []):
        itype = intent['type']
        if itype == 'snapshot.create':
            label = str(intent.get('label', '')).strip()
            kind = str(intent.get('kind', 'manual'))
            pinned = bool(intent.get('pinned', False))
            after = intent.get('cleanupAfterSec')
            if pinned and after is not None:
                raise StateExportError(f'snapshot.create「{label}」同時指定 pinned 與 cleanupAfterSec，原生 mfs 會拒絕。')
            sub_argv = ['create-snapshot', label, '--kind', kind]
            if after is not None:
                if not isinstance(after, int) or isinstance(after, bool) or after < 0:
                    raise StateExportError(f'cleanupAfterSec 必須是非負整數：{after!r}')
                sub_argv += ['--cleanup-after', str(after)]
            if pinned:
                sub_argv.append('--pinned')
            idx = add_step(intent, sub_argv, '在真 mfs dataset 建立快照；數字容量以真 ZFS 為準，不採用 Web 模擬 GB。')
            local_id = intent.get('localSnapshotId')
            if isinstance(local_id, str):
                created_step_by_local_id[local_id] = idx
        elif itype == 'snapshot.scheduleCleanup':
            snap_id = str(intent.get('snapshotId', ''))
            after = intent.get('afterSec', 0)
            if not isinstance(after, int) or isinstance(after, bool) or after < 0:
                raise StateExportError(f'scheduleCleanup 的 afterSec 必須是非負整數：{after!r}')
            if not include_seed_targets and snap_id in seed_ids:
                skipped.append({'intent': intent, 'reason': '內建 seed 快照預設略過排程清理（避免動到既有保護／救援快照）。'})
                continue
            if snap_id in created_step_by_local_id:
                dep = created_step_by_local_id[snap_id]
                placeholder = f'$SNAPSHOT_FROM_STEP_{dep}'
                add_step(intent, ['schedule-cleanup', placeholder, '--after', str(after)],
                         '排程清理本次匯入新建的快照；執行時從相依步驟 JSON 輸出代入真實 snapshot id。', depends_on=dep)
            else:
                add_step(intent, ['schedule-cleanup', snap_id, '--after', str(after)],
                         '目標非本次建立且非內建 seed；在真機執行前請先確認 snapshot id 存在。')
        elif itype == 'storage.compactPending':
            add_step(intent, ['compact', '--pending-only', '--dry-run'],
                     '安全起見只產生 dry-run 預覽；確認無誤後才由管理員手動加 --apply 執行。')
        elif itype in ('package.install', 'package.remove'):
            skipped.append({'intent': intent, 'reason': '套件為 web-json-sha256-mrpackage 格式（nativeCompatible=false），不自動轉成原生 mrpkg 安裝命令。'})

    package_intents = [i for i in raw.get('operationIntents', []) if i['type'].startswith('package.')]
    return {
        'format': PLAN_FORMAT,
        'schemaVersion': SCHEMA_VERSION,
        'source': raw.get('source', {}),
        'exportedAt': raw.get('exportedAt'),
        'safety': {
            'mode': raw['source']['mode'],
            'filesystemTarget': 'staging-only',
            'stagingRootRelativeToOut': 'staging',
            'packageNativeCompatible': False,
            'packageFormat': PACKAGE_FORMAT_WEB,
            'nativePackageFormat': 'zip-hmac-sha256-mrpackage',
            'compactMode': 'dry-run-only',
            'seedSnapshotsSkipped': sorted(seed_ids) if not include_seed_targets else [],
        },
        'files': files_plan,
        'steps': steps,
        'skipped': skipped,
        'packagePlan': {
            'nativeCompatible': False,
            'desiredInstalled': raw['packages']['installed'],
            'packageIntents': package_intents,
            'note': '真系統安裝套件須提供正式 ZIP＋HMAC-SHA256 .mrpkg 與金鑰，再執行 mrpkg install。此清單僅為期望狀態參考。',
        },
    }


def write_staging_files(raw: dict, out_dir: Path) -> int:
    """Write verified VFS nodes under out_dir/staging/filesystem. Never touches paths outside staging."""
    validate_export(raw)
    staging_root = (out_dir.resolve() / 'staging')
    fs_root = staging_root / 'filesystem'
    fs_root.mkdir(parents=True, exist_ok=True)

    # Directories first (shallow to deep), then files, then apply permissions.
    ordered = sorted(raw['filesystem']['nodes'], key=lambda n: (n['type'] != 'directory', n['path'].count('/'), n['path']))
    file_count = 0
    for node in ordered:
        target_rel = staging_rel_for_virtual(node['path'])
        target = (out_dir.resolve() / 'staging' / target_rel).resolve()
        if not target.is_relative_to(staging_root):
            raise StateExportError(f'路徑逃逸 staging 目錄，已中止：{node["path"]}')
        if node['type'] == 'directory':
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = node['content'].encode('utf-8')
        target.write_bytes(payload)
        if hashlib.sha256(target.read_bytes()).hexdigest() != node['sha256'].lower():
            raise StateExportError(f'寫入後 SHA-256 不符：{node["path"]}')
        file_count += 1
    # Apply modes after contents are written (read-only files must not block their own creation).
    for node in ordered:
        target = (staging_root / staging_rel_for_virtual(node['path'])).resolve()
        os.chmod(target, node.get('mode', 0o755) & 0o777)
    return file_count


def run_simulated_plan(plan: dict, work_dir: Path, native_dir: Path) -> list[dict]:
    """Execute plan steps against native mfs --simulate (isolated JSON backend, no ZFS)."""
    sim_state = work_dir / 'sim-state.json'
    registry = work_dir / 'mfs-registry.json'
    base_cmd = [
        sys.executable, '-c', 'from moonrise_core.cli import mfs_main; raise SystemExit(mfs_main())',
        '--simulate', '--sim-state', str(sim_state), '--registry', str(registry),
        '--dataset', 'moonriseimport', '--json',
    ]
    env = dict(os.environ)
    env['PYTHONPATH'] = str(native_dir.resolve()) + (os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
    outputs: dict[int, dict] = {}
    results: list[dict] = []
    for step in plan['steps']:
        sub_argv = list(step['subArgv'])
        dep = step.get('snapshotRefFromStep')
        if dep is not None:
            prior = outputs[dep]
            resolved = prior.get('zfs_name') or prior.get('id')
            sub_argv = [resolved if arg == f'$SNAPSHOT_FROM_STEP_{dep}' else arg for arg in sub_argv]
        proc = subprocess.run(base_cmd + sub_argv, capture_output=True, text=True, env=env)
        parsed = None
        if proc.returncode == 0 and proc.stdout.strip():
            parsed = json.loads(proc.stdout)
        results.append({'step': step['step'], 'argv': sub_argv, 'exitCode': proc.returncode, 'stdout': proc.stdout.strip(), 'stderr': proc.stderr.strip()})
        if proc.returncode != 0:
            raise RuntimeError(f"模擬重放步驟 {step['step']} 失敗：{' '.join(sub_argv)}\n{proc.stderr}")
        outputs[step['step']] = parsed if isinstance(parsed, dict) else {}
    return results


def render_report(raw: dict, plan: dict) -> str:
    file_nodes = [f for f in plan['files'] if f['type'] == 'file']
    dir_nodes = [f for f in plan['files'] if f['type'] == 'directory']
    lines = [
        'Moonrise JSON 狀態匯入計畫報告（web-simulated → FreeBSD mfs staging）',
        '=' * 68,
        f"匯出時間：{plan.get('exportedAt')}　來源：{plan.get('source', {}).get('productLabel', 'Moonrise')}（web-simulated）",
        '',
        '安全邊界（務必先讀）：',
        f"1. 檔案：{len(file_nodes)} 個檔案、{len(dir_nodes)} 個目錄全部通過 SHA-256 校驗；只映射到 <輸出目錄>/staging/filesystem/ 下。",
        '   例如虛擬 /etc/passwd 對應 staging/filesystem/etc/passwd，絕對不會覆蓋 FreeBSD 真正的 /etc/passwd。',
        '2. 套件：網頁 .mrpkg 是 JSON＋SHA-256（nativeCompatible=false），跟原生 ZIP＋HMAC-SHA256 格式不同。',
        f"   目前期望已安裝清單共 {len(plan['packagePlan']['desiredInstalled'])} 個；要在真機安裝需準備正式原生 .mrpkg 與簽章金鑰。",
        f"3. 快照：依操作意圖產生 {len(plan['steps'])} 個 mfs 步驟（compact 一律 dry-run）；略過 {len(plan['skipped'])} 項（含 seed 快照與套件意圖）。",
        '',
        'MFS 步驟預覽（argv 陣列，非 shell 字串）：',
    ]
    for step in plan['steps']:
        lines.append(f"  [{step['step']}] {' '.join(step['argv'])}")
        lines.append(f"       說明：{step['note']}")
    if plan['skipped']:
        lines.append('')
        lines.append('略過項目：')
        for item in plan['skipped']:
            lines.append(f"  - {item['intent']['type']}：{item['reason']}")
    return '\n'.join(lines) + '\n'


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path, help='Moonrise 匯出的 JSON 檔案路徑')
    parser.add_argument('--out', type=Path, required=True, help='輸出目錄（寫入 import-plan.json、import-report.txt）')
    parser.add_argument('--mfs-bin', default='mfs', help='真機 mfs 指令路徑（僅寫進計畫 argv，不會自動執行）')
    parser.add_argument('--dataset', help='指定 mfs dataset（寫入計畫全域旗標）')
    parser.add_argument('--include-seed-targets', action='store_true', help='允許對內建 seed 快照排程清理（預設略過）')
    parser.add_argument('--write-files', action='store_true', help='把已驗證檔案安全寫入 <out>/staging/filesystem/')
    parser.add_argument('--execute-simulated', action='store_true', help='用原生 mfs --simulate 在 <out>/sim-run 重放 mfs 步驟驗證（不碰 ZFS）')
    args = parser.parse_args(argv)

    raw = validate_export(json.loads(args.input.read_text(encoding='utf-8')))
    plan = build_import_plan(raw, mfs_bin=args.mfs_bin, dataset=args.dataset, include_seed_targets=args.include_seed_targets)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / 'import-plan.json').write_text(json.dumps(plan, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    (args.out / 'import-report.txt').write_text(render_report(raw, plan), encoding='utf-8')

    summary = {'plan': str(args.out / 'import-plan.json'), 'steps': len(plan['steps']), 'skipped': len(plan['skipped'])}
    if args.write_files:
        summary['filesWritten'] = write_staging_files(raw, args.out)
    if args.execute_simulated:
        native_dir = Path(__file__).resolve().parents[1] / 'native'
        sim_dir = args.out / 'sim-run'
        sim_dir.mkdir(parents=True, exist_ok=True)
        results = run_simulated_plan(plan, sim_dir, native_dir)
        (sim_dir / 'sim-results.json').write_text(json.dumps(results, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        summary['simulatedStepsRun'] = len(results)
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
