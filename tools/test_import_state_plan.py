#!/usr/bin/env python3
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import import_state_plan as isp  # noqa: E402


def make_node(path: str, ntype: str = 'file', content: str = '', mode: int = 0o644) -> dict:
    return {
        'path': path, 'type': ntype, 'content': content, 'mode': mode, 'owner': 'holly',
        'modifiedAt': 1_700_000_000_000, 'readOnly': False,
        'sha256': hashlib.sha256(content.encode('utf-8')).hexdigest(),
    }


def make_export() -> dict:
    return {
        'format': 'moonrise-state-export',
        'schemaVersion': 1,
        'exportedAt': '2026-12-28T14:00:00.000Z',
        'source': {'app': 'Moonrise', 'version': '1.0.2', 'build': '24B61', 'mode': 'web-simulated', 'productLabel': 'Moonrise 1.0.2'},
        'filesystem': {
            'rootMapping': '<staging>/filesystem',
            'nodes': [
                make_node('/', 'directory', '', 0o755),
                make_node('/etc', 'directory', '', 0o755),
                make_node('/etc/passwd', 'file', 'simulated-passwd-entry\n', 0o444),
                make_node('/Users/holly/hello.txt', 'file', 'hello moonrise 中文\n', 0o644),
            ],
        },
        'packages': {
            'packageFormat': isp.PACKAGE_FORMAT_WEB,
            'nativeCompatible': False,
            'installed': [{'manifest': {'id': 'stellar', 'name': 'Stellar Notes', 'version': '2.4.1', 'publisher': 'Northlight Labs', 'sizeMB': 38.4, 'architecture': 'universal'}, 'installedAt': 1, 'installPath': '/Applications/Stellar Notes.app', 'integrity': 'sha256:abc'}],
        },
        'mfs': {'version': '4.2.1', 'container': 'disk3', 'snapshots': [], 'seedSnapshotIds': list(isp.DEFAULT_SEED_IDS)},
        'operationIntents': [
            {'type': 'snapshot.create', 'at': 1, 'label': 'Before Update', 'kind': 'manual', 'localSnapshotId': 'com.moonshot.mr.manual.20261228T140000'},
            {'type': 'snapshot.scheduleCleanup', 'at': 2, 'snapshotId': 'com.moonshot.mr.manual.20261228T140000', 'afterSec': 3600},
            {'type': 'snapshot.scheduleCleanup', 'at': 3, 'snapshotId': isp.DEFAULT_SEED_IDS[0], 'afterSec': 10},
            {'type': 'storage.compactPending', 'at': 4},
            {'type': 'package.install', 'at': 5, 'packageId': 'stellar', 'name': 'Stellar Notes', 'version': '2.4.1'},
        ],
        'cwd': '/Users/holly', 'lastExitCode': 0, 'installCounter': 0,
    }


class ImportStatePlanTests(unittest.TestCase):
    def test_plan_skips_seed_and_keeps_compact_dry_run_and_package_honest(self):
        raw = make_export()
        plan = isp.build_import_plan(raw, mfs_bin='mfs', dataset='zroot/mfs')
        self.assertEqual(plan['format'], isp.PLAN_FORMAT)
        sub_argv = [s['subArgv'] for s in plan['steps']]
        self.assertEqual(sub_argv[0][:3], ['create-snapshot', 'Before Update', '--kind'])
        # schedule-cleanup on newly created snapshot uses step reference, not web-simulated id
        sched = plan['steps'][1]
        self.assertEqual(sched['dependsOnStep'], 0)
        self.assertTrue(sched['subArgv'][1].startswith('$SNAPSHOT_FROM_STEP_'))
        # compact step must be dry-run only (never --apply)
        compact_steps = [s for s in plan['steps'] if s['subArgv'][0] == 'compact']
        self.assertEqual(len(compact_steps), 1)
        self.assertIn('--dry-run', compact_steps[0]['subArgv'])
        self.assertNotIn('--apply', compact_steps[0]['subArgv'])
        self.assertFalse(any('--apply' in token for s in plan['steps'] for token in s['subArgv']))
        # seed schedule (1) + package intent (1) skipped
        self.assertEqual(len(plan['skipped']), 2)
        self.assertFalse(plan['packagePlan']['nativeCompatible'])
        self.assertTrue(all(s['intent']['type'].startswith('snapshot.') or s['intent']['type'] == 'storage.compactPending' for s in plan['steps']))

    def test_staging_write_maps_etc_safely_and_never_escapes(self):
        raw = make_export()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'out'
            count = isp.write_staging_files(raw, out)
            self.assertEqual(count, 2)
            passwd = out / 'staging' / 'filesystem' / 'etc' / 'passwd'
            self.assertEqual(passwd.read_text(), 'simulated-passwd-entry\n')
            self.assertEqual((out / 'staging' / 'filesystem' / 'Users' / 'holly' / 'hello.txt').read_text(), 'hello moonrise 中文\n')
            # Confirm nothing was written into the temp root itself outside <out>/staging
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ['out'])
            self.assertEqual(sorted(p.name for p in out.iterdir()), ['staging'])

            bad = make_export()
            bad['filesystem']['nodes'].append(make_node('/Users/holly/../../escape.txt', 'file', 'bad'))
            with self.assertRaises(isp.StateExportError):
                isp.write_staging_files(bad, Path(tmp) / 'bad-out')
            self.assertFalse((Path(tmp) / 'bad-out').exists())

    def test_rejects_tampering_bad_schema_and_pinned_cleanup_conflict(self):
        tampered = make_export()
        tampered['filesystem']['nodes'][2]['content'] = 'evil-root-account'
        with self.assertRaises(isp.StateExportError):
            isp.build_import_plan(tampered)

        for bad_path in ['../../etc/passwd', '/a/../b', '/a\\b', 'no-slash', '/a//b', '/bad\x00path']:
            bad = make_export()
            node = make_node(bad_path, 'file', 'x')
            bad['filesystem']['nodes'].append(node)
            with self.assertRaises(isp.StateExportError, msg=bad_path):
                isp.build_import_plan(bad)

        wrong_native = make_export()
        wrong_native['packages']['nativeCompatible'] = True
        with self.assertRaises(isp.StateExportError):
            isp.build_import_plan(wrong_native)

        conflict = make_export()
        conflict['operationIntents'].append({'type': 'snapshot.create', 'at': 9, 'label': 'L', 'kind': 'manual', 'pinned': True, 'cleanupAfterSec': 5, 'localSnapshotId': 'x'})
        with self.assertRaises(isp.StateExportError):
            isp.build_import_plan(conflict)

    def test_cli_and_simulated_replay_with_native_mfs(self):
        raw = make_export()
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'export.json'
            out = Path(tmp) / 'import-out'
            src.write_text(json.dumps(raw, ensure_ascii=False), encoding='utf-8')
            rc = isp.main([str(src), '--out', str(out), '--write-files', '--execute-simulated'])
            self.assertEqual(rc, 0)
            self.assertTrue((out / 'import-plan.json').is_file())
            self.assertTrue((out / 'import-report.txt').is_file())
            sim_results = json.loads((out / 'sim-run' / 'sim-results.json').read_text(encoding='utf-8'))
            self.assertTrue(all(r['exitCode'] == 0 for r in sim_results), sim_results)
            # Native registry must show the replayed snapshot in Pending Cleanup after schedule-cleanup
            registry = json.loads((out / 'sim-run' / 'mfs-registry.json').read_text(encoding='utf-8'))
            snaps = registry['snapshots']
            self.assertEqual(len(snaps), 1)
            snap = next(iter(snaps.values()))
            self.assertEqual(snap['status'], 'Pending Cleanup')
            self.assertEqual(snap['label'], 'Before Update')

            # Two manual snapshots in the same second must not collide on native zfs snapshot names
            dup = make_export()
            dup['operationIntents'] = [
                {'type': 'snapshot.create', 'at': 1, 'label': 'First', 'kind': 'manual', 'localSnapshotId': 'local-1'},
                {'type': 'snapshot.create', 'at': 2, 'label': 'Second', 'kind': 'manual', 'localSnapshotId': 'local-2'},
                {'type': 'snapshot.scheduleCleanup', 'at': 3, 'snapshotId': 'local-2', 'afterSec': 120},
            ]
            dup_src = Path(tmp) / 'dup.json'
            dup_out = Path(tmp) / 'dup-out'
            dup_src.write_text(json.dumps(dup), encoding='utf-8')
            self.assertEqual(isp.main([str(dup_src), '--out', str(dup_out), '--execute-simulated']), 0)
            dup_reg = json.loads((dup_out / 'sim-run' / 'mfs-registry.json').read_text(encoding='utf-8'))
            self.assertEqual(len(dup_reg['snapshots']), 2)
            labels = {s['label']: s['status'] for s in dup_reg['snapshots'].values()}
            self.assertEqual(labels, {'First': 'Active', 'Second': 'Pending Cleanup'})

    def test_cli_reads_web_fixture_env_if_provided(self):
        import os
        fixture = os.environ.get('MOONRISE_WEB_FIXTURE')
        if not fixture:
            self.skipTest('MOONRISE_WEB_FIXTURE not set')
        raw = json.loads(Path(fixture).read_text(encoding='utf-8'))
        isp.validate_export(raw)
        plan = isp.build_import_plan(raw)
        with tempfile.TemporaryDirectory() as tmp:
            written = isp.write_staging_files(raw, Path(tmp))
            self.assertGreater(written, 0)
        self.assertIsInstance(plan['steps'], list)


if __name__ == '__main__':
    unittest.main(verbosity=2)
