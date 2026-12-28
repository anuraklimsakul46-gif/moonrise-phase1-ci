import { describe, expect, it } from 'vitest';
import { MemoryRepository, SystemStore, createInitialSystemState } from '../src/core/persistence';
import { TerminalEngine } from '../src/core/terminal';

async function setup() {
  const repo = new MemoryRepository();
  const store = new SystemStore(createInitialSystemState(1000), repo);
  return { store, terminal: new TerminalEngine(store), repo };
}

describe('Terminal engine uses system state', () => {
  it('implements mfs help, list and snapshot metadata with error codes', async () => {
    const { terminal } = await setup();
    expect(terminal.execute('command -v mfs').stdout.trim()).toBe('/usr/sbin/mfs');
    expect(terminal.execute('mfs list-snapshots').stdout).toContain('Pending Cleanup');
    expect(terminal.execute('mfs snapshot-info rescue').stdout).toContain('Unique Extents (estimated): 6.4 GB');
    expect(terminal.execute('mfs snapshot-info does-not-exist').exitCode).toBe(2);
    expect(terminal.execute('not-a-command').exitCode).toBe(127);
  });

  it('exposes the same post-cleanup state to CLI and filesystem state', async () => {
    const { store, terminal } = await setup();
    const before = terminal.execute('mfs status').stdout;
    expect(before).toContain('Purgeable unique extents: 6.4 GB');
    const cleaned = terminal.runNow();
    expect(cleaned.exitCode).toBe(0);
    expect(terminal.execute('mfs status').stdout).toContain('Available space: 190.4 GB');
    expect(terminal.execute('mfs list-snapshots').stdout).not.toContain('Pending Cleanup');
    expect(terminal.execute('df -h /').stdout).toContain('190Gi');
  });

  it('reads and writes virtual files and persists them through the repository', async () => {
    const { store, terminal, repo } = await setup();
    expect(terminal.execute('echo hello > note.txt').exitCode).toBe(0);
    expect(terminal.execute('cat note.txt').stdout.trim()).toBe('hello');
    expect(terminal.execute('cat /etc/moonrise-release').stdout).toContain('24B61');
    expect(terminal.execute('echo blocked > /System/should-fail').exitCode).not.toBe(0);
    await store.flush();
    const reloaded = await SystemStore.create(repo);
    expect(reloaded.state.filesystem.some(n => n.path === '/Users/holly/note.txt' && n.content === 'hello')).toBe(true);
  });
});
