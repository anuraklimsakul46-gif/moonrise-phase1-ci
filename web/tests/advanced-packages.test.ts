import { describe, expect, it } from 'vitest';
import { createCatalogPackage, installResolvedPackage, uninstallPackage } from '../src/core/packages';
import { VirtualFileSystem, initialFilesystem } from '../src/core/vfs';
import { MemoryRepository, SystemStore, createInitialSystemState } from '../src/core/persistence';
import { TerminalEngine } from '../src/core/terminal';

describe('Package dependencies and removal', () => {
  it('resolves dependency order automatically and protects depended-on packages', async () => {
    const vfs = new VirtualFileSystem(initialFilesystem());
    const installed = await installResolvedPackage('lumen', createCatalogPackage, vfs, []);
    expect(installed.map(p => p.manifest.id)).toEqual(['archive', 'lumen']);
    expect(() => uninstallPackage('archive', vfs, installed)).toThrow('required by Lumen Studio');
    const withoutLumen = uninstallPackage('lumen', vfs, installed);
    const withoutArchive = uninstallPackage('archive', vfs, withoutLumen);
    expect(withoutArchive).toHaveLength(0);
    expect(vfs.get('/Applications/Lumen Studio.app')).toBeUndefined();
  });

  it('terminal package removal updates state and files', async () => {
    const store = new SystemStore(createInitialSystemState(), new MemoryRepository());
    const terminal = new TerminalEngine(store);
    const vfs = new VirtualFileSystem(store.state.filesystem);
    const installed = await installResolvedPackage('kcode', createCatalogPackage, vfs, []);
    store.update(s => { s.filesystem = vfs.toJSON(); s.installed = installed; });
    expect(terminal.execute('pkg remove pulse').exitCode).toBe(1); // protected by Kimi Code
    expect(terminal.execute('pkg remove kcode').exitCode).toBe(0);
    expect(store.state.installed.map(p => p.manifest.id)).toEqual(['pulse']);
  });
});

describe('Virtual filesystem operations', () => {
  it('copies, removes and rejects protected removals', () => {
    const vfs = new VirtualFileSystem(initialFilesystem());
    vfs.writeFile('/Users/holly/a.txt', 'data');
    vfs.mkdir('/Users/holly/folder');
    vfs.copy('/Users/holly/a.txt', '/Users/holly/folder');
    expect(vfs.readFile('/Users/holly/folder/a.txt')).toBe('data');
    vfs.remove('/Users/holly/folder');
    expect(vfs.get('/Users/holly/folder')).toBeUndefined();
    expect(() => vfs.remove('/System')).toThrow('Operation not permitted');
  });
});
