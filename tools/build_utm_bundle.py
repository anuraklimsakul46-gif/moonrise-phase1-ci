#!/usr/bin/env python3
"""Build a ready-to-open UTM .utm bundle (and .zip) around a verified qcow2 image.

config.plist layout matches UTM's own Configuration/UTMQemuConfiguration*.swift CodingKeys
(ConfigurationVersion=4, Backend="QEMU", data directory "Data").
"""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import plistlib
import shutil
import uuid
import zipfile

BUNDLE_NAME = 'Moonrise-1.0.2-FreeBSD15.2-arm64.utm'
ZIP_NAME = 'Moonrise-1.0.2-FreeBSD15.2-arm64-UTM.zip'


def make_configplist(bundle_uuid: uuid.UUID, drive_uuid: uuid.UUID, mac_address: str) -> dict:
    image_name = f'{drive_uuid}.qcow2'
    return {
        'Backend': 'QEMU',
        'ConfigurationVersion': 4,
        'Information': {
            'Name': 'Moonrise 1.0.2 (FreeBSD 15.2 ARM64)',
            'Icon': 'other',
            'IconCustom': False,
            'Notes': 'Moonrise 1.0.2 (Build 24B61) — FreeBSD 15.2 ARM64 + OpenZFS (MFS). User: moonrise (non-root), password: moonrise. RAM 2048 MB.',
            'UUID': str(bundle_uuid).upper(),
        },
        'System': {
            'Architecture': 'aarch64',
            'Target': 'virt',
            'CPU': 'default',
            'CPUFlagsAdd': [],
            'CPUFlagsRemove': [],
            'CPUCount': 4,
            'ForceMulticore': False,
            'MemorySize': 2048,
            'JITCacheSize': 0,
        },
        'QEMU': {
            'DebugLog': False,
            'UEFIBoot': True,
            'RNGDevice': True,
            'BalloonDevice': False,
            'TPMDevice': False,
            'Hypervisor': True,
            'TSO': False,
            'RTCLocalTime': False,
            'PS2Controller': False,
            'InterruptRemapping': True,
            'MemoryLock': True,
            'AdditionalArguments': [],
        },
        'Input': {
            'UsbBusSupport': '2.0',
            'UsbSharing': False,
            'MaximumUsbShare': 0,
        },
        'Sharing': {
            'DirectoryShareMode': 'None',
            'DirectoryShareReadOnly': False,
            'ClipboardSharing': False,
        },
        'Display': [
            {
                'Hardware': 'virtio-gpu-pci',
                'DynamicResolution': False,
                'UpscalingFilter': 'Nearest',
                'DownscalingFilter': 'Linear',
                'NativeResolution': False,
            }
        ],
        'Drive': [
            {
                'ImageName': image_name,
                'ImageType': 'Disk',
                'Interface': 'VirtIO',
                'InterfaceVersion': 0,
                'Identifier': str(drive_uuid).upper(),
                'ReadOnly': False,
            }
        ],
        'Network': [
            {
                'Mode': 'Shared',
                'Hardware': 'virtio-net-pci',
                'MacAddress': mac_address,
                'IsolateFromHost': False,
                'PortForward': [],
            }
        ],
        'Serial': [
            {
                'Mode': 'Ptty',
                'Target': 'Auto',
                'WaitForConnection': False,
                'RemoteConnectionAllowed': False,
            }
        ],
        'Sound': [],
    }


def build_utm_bundle(qcow2: Path, out_dir: Path, efi_vars_template: Path | None = None,
                     screenshot: Path | None = None) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    bundle_uuid = uuid.uuid4()
    drive_uuid = uuid.uuid4()
    bundle_dir = out_dir / BUNDLE_NAME
    data_dir = bundle_dir / 'Data'
    data_dir.mkdir(parents=True, exist_ok=True)

    image_name = f'{drive_uuid}.qcow2'
    target_image = data_dir / image_name
    if target_image.exists():
        target_image.unlink()
    try:
        os.link(qcow2, target_image)  # same filesystem on CI runner: zero extra copy
    except OSError:
        shutil.copy2(qcow2, target_image)

    if efi_vars_template and efi_vars_template.is_file():
        shutil.copy2(efi_vars_template, data_dir / 'efi_vars.fd')
    if screenshot and screenshot.is_file():
        shutil.copy2(screenshot, bundle_dir / 'screenshot.png')

    config = make_configplist(bundle_uuid, drive_uuid, '52:54:00:22:61:01')
    plist_bytes = plistlib.dumps(config, fmt=plistlib.FMT_XML, sort_keys=False)
    (bundle_dir / 'config.plist').write_bytes(plist_bytes)
    # Round-trip check via plistlib so malformed plists fail before packaging.
    parsed = plistlib.loads((bundle_dir / 'config.plist').read_bytes())
    assert parsed['System']['MemorySize'] == 2048 and parsed['Backend'] == 'QEMU'

    zip_path = out_dir / ZIP_NAME
    if zip_path.exists():
        zip_path.unlink()
    # Store pre-compressed qcow2 with ZIP_STORED? qcow2 is uncompressed; deflate level 6 compresses zero blocks.
    with zipfile.ZipFile(zip_path, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for path in sorted(bundle_dir.rglob('*')):
            arc = str(path.relative_to(out_dir))
            if path.is_file():
                zf.write(path, arcname=arc)
            else:
                zf.writestr(arc.rstrip('/') + '/', b'')

    sha256 = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    return {
        'zip': str(zip_path),
        'zipBytes': zip_path.stat().st_size,
        'zipSha256': sha256,
        'bundleDir': str(bundle_dir),
        'imageInsideBundle': image_name,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--qcow2', type=Path, required=True)
    ap.add_argument('--out-dir', type=Path, required=True)
    ap.add_argument('--efi-vars-template', type=Path, default=None)
    ap.add_argument('--screenshot', type=Path, default=None)
    args = ap.parse_args()
    info = build_utm_bundle(args.qcow2, args.out_dir, args.efi_vars_template, args.screenshot)
    print(info)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
