import { describe, expect, it } from 'vitest';
import { MemoryRepository, SystemStore, createInitialSystemState } from '../src/core/persistence';
import { TerminalEngine } from '../src/core/terminal';
import { parseStateExport, serializeStateExport } from '../src/core/stateTransfer';
import { createCatalogPackage, installMRPackage } from '../src/core/packages';
import { VirtualFileSystem } from '../src/core/vfs';
import type { SystemState } from '../src/core/types';

async function makeStore(): Promise<{ store: SystemStore; terminal: TerminalEngine }> {
  const store = new SystemStore(createInitialSystemState(1_000_000), new MemoryRepository());
  return { store, terminal: new TerminalEngine(store) };
}

describe('Moonrise JSON state export and import', () => {
  it('round-trips files, installed packages, snapshots and operation intents', async () => {
    const { store, terminal } = await makeStore();
    expect(terminal.execute('echo roundtrip-data > hello.txt').exitCode).toBe(0);
    const pkg = await createCatalogPackage('stellar');
    const vfs = new VirtualFileSystem(store.state.filesystem, store.state.cwd);
    const installed = await installMRPackage(pkg, vfs, store.state.installed, 12345);
    store.update(s => { s.filesystem = vfs.toJSON(); s.installed = installed; });
    expect(terminal.execute('mfs create-snapshot "Before Update" --cleanup-after 120').exitCode).toBe(0);
    expect(terminal.execute('mfs schedule-cleanup daily --after 60').exitCode).toBe(0);

    const text = await serializeStateExport(store.state, 1_700_000_000_000);
    expect(JSON.parse(text)).toMatchObject({
      format: 'moonrise-state-export', schemaVersion: 1,
      source: { mode: 'web-simulated' },
      packages: { packageFormat: 'web-json-sha256-mrpackage', nativeCompatible: false },
    });
    const parsed = await parseStateExport(text);
    expect(parsed.summary.fileCount).toBe(store.state.filesystem.filter(n => n.type === 'file').length);
    expect(parsed.state.installed.map(p => p.manifest.id)).toEqual(['stellar']);
    expect(parsed.state.mfs.snapshots).toEqual(store.state.mfs.snapshots);
    expect(parsed.state.operationLog).toEqual(store.state.operationLog);
    expect(parsed.state.filesystem.find(n => n.path === '/Users/holly/hello.txt')?.content).toBe('roundtrip-data');

    // Re-imported state also works in a fresh SystemStore (IndexedDB merge path).
    const reloaded = await SystemStore.create(new MemoryRepository(parsed.state));
    expect(reloaded.state.operationLog).toHaveLength(2);
  });

  it('rejects tampered file contents, unsafe paths and unsupported envelopes without side effects', async () => {
    const { store } = await makeStore();
    const exported = JSON.parse(await serializeStateExport(store.state));
    const fileIndex = exported.filesystem.nodes.findIndex((n: { type: string }) => n.type === 'file');

    const tampered = structuredClone(exported);
    tampered.filesystem.nodes[fileIndex].content += 'HACKED';
    await expect(parseStateExport(JSON.stringify(tampered))).rejects.toThrow('SHA-256');

    for (const badPath of ['../../etc/passwd', '/a/../b', '/a\\b', '/a//b', 'relative/path', '/a/b/']) {
      const bad = structuredClone(exported);
      bad.filesystem.nodes[fileIndex].path = badPath;
      await expect(parseStateExport(JSON.stringify(bad))).rejects.toThrow('路徑');
    }

    const wrongSchema = { ...structuredClone(exported), schemaVersion: 2 };
    await expect(parseStateExport(JSON.stringify(wrongSchema))).rejects.toThrow('schemaVersion');
    const wrongNative = structuredClone(exported);
    wrongNative.packages.nativeCompatible = true;
    await expect(parseStateExport(JSON.stringify(wrongNative))).rejects.toThrow('packageFormat');
    await expect(parseStateExport('x'.repeat(32 * 1024 * 1024 + 1))).rejects.toThrow('32 MB');
  });

  it('logs snapshot and compact intents via mfs CLI and protects pinned snapshots', async () => {
    const { store, terminal } = await makeStore();
    expect(terminal.execute('mfs create-snapshot Locked --pinned --cleanup-after 10').exitCode).not.toBe(0);
    expect(terminal.execute('mfs schedule-cleanup update --after 30').exitCode).toBe(2);

    const created = terminal.execute('mfs create-snapshot Work --pinned');
    expect(created.exitCode).toBe(0);
    expect(created.stdout).toContain('State: Pinned');
    const id = created.stdout.match(/Created snapshot: (\S+)/)?.[1] || '';
    expect(id).toBeTruthy();

    expect(terminal.execute(`mfs schedule-cleanup ${id} --after 30`).exitCode).toBe(2);
    expect(terminal.execute('mfs schedule-cleanup daily --after 30').exitCode).toBe(0);
    expect(terminal.execute('mfs compact --pending-only --dry-run').exitCode).toBe(0);
    terminal.execute('mfs compact --pending-only --now');

    const types = store.state.operationLog.map(item => item.type);
    expect(types).toEqual(['snapshot.create', 'snapshot.scheduleCleanup', 'storage.compactPending']);
  });

  it('defaults operationLog to [] when loading an older saved state', async () => {
    const legacy = createInitialSystemState(1) as Partial<SystemState>;
    delete legacy.operationLog;
    const store = await SystemStore.create(new MemoryRepository(legacy as SystemState));
    expect(store.state.operationLog).toEqual([]);
  });
});
