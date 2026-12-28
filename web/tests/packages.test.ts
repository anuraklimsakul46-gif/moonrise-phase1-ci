import { describe, expect, it } from 'vitest';
import { createCatalogPackage, installMRPackage } from '../src/core/packages';
import { VirtualFileSystem, initialFilesystem } from '../src/core/vfs';
import type { MRPackage } from '../src/core/types';

describe('MRPackage installation', () => {
  it('verifies and installs into virtual Applications and supports clean reinstall', async () => {
    const pkg = await createCatalogPackage('stellar');
    const vfs = new VirtualFileSystem(initialFilesystem());
    const installed = await installMRPackage(pkg, vfs, [], 1234);
    expect(installed).toHaveLength(1);
    expect(vfs.get('/Applications/Stellar Notes.app/Contents/Info.json')?.type).toBe('file');
    const updated = await installMRPackage(pkg, vfs, installed, 5678);
    expect(updated).toHaveLength(1);
    expect(updated[0].installedAt).toBe(5678);
    expect(vfs.nodes.filter(n => n.path.startsWith('/Applications/Stellar Notes.app')).length).toBeGreaterThan(1);
  });

  it('rejects tampered payload and unsafe traversal paths', async () => {
    const pkg = await createCatalogPackage('stellar');
    const tampered = structuredClone(pkg) as MRPackage;
    tampered.files['Contents/Info.json'] = 'changed after signing';
    await expect(installMRPackage(tampered, new VirtualFileSystem(initialFilesystem()), [])).rejects.toThrow('integrity');

    const unsafe = structuredClone(pkg) as MRPackage;
    unsafe.files['../escape.txt'] = 'bad';
    await expect(installMRPackage(unsafe, new VirtualFileSystem(initialFilesystem()), [])).rejects.toThrow('Unsafe package path');
  });
});
