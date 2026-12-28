#!/usr/bin/env python3
from __future__ import annotations

import hashlib
from pathlib import Path
import plistlib
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_utm_bundle as bub  # noqa: E402
import build_utm_guide as bug  # noqa: E402


class UtmBundleAndGuideTests(unittest.TestCase):
    def test_bundle_config_and_zip_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            qcow2 = root / 'disk.qcow2'
            qcow2.write_bytes(b'QFI\xfb' + b'\x00' * 4096)
            png = root / 'shot.png'
            png.write_bytes(b'\x89PNG\r\n\x1a\nfakepng')
            info = bub.build_utm_bundle(qcow2, root / 'out', screenshot=png)
            self.assertEqual(info['zipBytes'] > 0, True)
            self.assertEqual(len(info['zipSha256']), 64)
            self.assertLess(info['zipBytes'], 2 * 1024 * 1024 * 1024)
            with zipfile.ZipFile(info['zip']) as zf:
                names = zf.namelist()
                self.assertIn(f"{bub.BUNDLE_NAME}/config.plist", names)
                self.assertTrue(any(n.endswith('.qcow2') and n.startswith(bub.BUNDLE_NAME + '/Data/') for n in names))
                cfg = plistlib.loads(zf.read(f"{bub.BUNDLE_NAME}/config.plist"))
            self.assertEqual(cfg['Backend'], 'QEMU')
            self.assertEqual(cfg['ConfigurationVersion'], 4)
            self.assertEqual(cfg['System']['Architecture'], 'aarch64')
            self.assertEqual(cfg['System']['MemorySize'], 2048)
            self.assertTrue(cfg['QEMU']['UEFIBoot'])
            self.assertEqual(cfg['Drive'][0]['Interface'], 'VirtIO')
            self.assertEqual(cfg['Network'][0]['Mode'], 'Shared')
            # Every imageName referenced in plist must exist in zip
            expected_path = f"{bub.BUNDLE_NAME}/Data/{cfg['Drive'][0]['ImageName']}"
            with zipfile.ZipFile(info['zip']) as zf:
                self.assertIn(expected_path, zf.namelist())

    def test_guide_placeholders_replaced_and_buttons_verified(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / 'guide.html'
            bug.write_guide(out, {
                'zip_sha256': 'a' * 64,
                'qcow2_sha256': 'b' * 64,
                'zip_size_mb': '1234.5',
                'run_url': 'https://github.com/example/repo/actions/runs/1',
                'release_url': 'https://github.com/example/repo/releases/tag/phase34',
                'image_inner_qcow2_sha256': 'c' * 64,
            })
            html = out.read_text(encoding='utf-8')
            self.assertNotIn('{{', html)
            for required in ['2048 MB', 'UTM', 'RAM', 'Moonrise', 'moonrise', 'a' * 64, 'QEMU', 'UTM 待驗證', 'The Unarchiver']:
                self.assertIn(required, html, required)


if __name__ == '__main__':
    unittest.main(verbosity=2)
