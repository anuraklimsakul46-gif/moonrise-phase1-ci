import { describe, expect, it } from 'vitest';
import { NativeBridge } from '../src/core/nativeBridge';
import { NativeAdapter, mapNativeStatusToMFS, shouldProbeNativeLocation } from '../src/core/nativeAdapter';
import { MemoryRepository, SystemStore, createInitialSystemState } from '../src/core/persistence';
import { TerminalEngine } from '../src/core/terminal';

interface Call { method: string; path: string; body?: Record<string, unknown>; auth?: string }

function makeFakeFetch(state: { snapshots: Record<string, unknown>[]; rejectSchedule?: boolean }) {
  const calls: Call[] = [];
  const fakeFetch: typeof fetch = (async (input: string | URL | Request, init?: RequestInit) => {
    const url = String(input);
    const path = url.replace('http://127.0.0.1:8765', '');
    const method = init?.method || 'GET';
    const headers = (init?.headers || {}) as Record<string, string>;
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ method, path, body, auth: headers.Authorization });
    const json = (status: number, data: unknown) => new Response(JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json' } });
    if (path === '/v1/health') return json(200, { ok: true, mode: 'native-zfs' });
    if (path === '/v1/mfs/status') {
      return json(200, {
        container: 'zroot/moonrise', available_gb: 11.234, snapshot_count: state.snapshots.length,
        pending_cleanup_count: state.snapshots.filter(s => s.status === 'Pending Cleanup').length,
        purgeable_unique_gb: 0.125, snapshots: state.snapshots,
        pool: { pool: 'zroot', size_bytes: 16_000_000_000, allocated_bytes: 4_766_000_000, free_bytes: 11_234_000_000, free_decimal_gb: 11.234 },
      });
    }
    if (path === '/v1/mfs/snapshots' && method === 'POST') {
      const snap = { zfs_name: `zroot/moonrise@${String(body.kind)}-test`, label: body.label, status: body.pinned ? 'Pinned' : 'Active', referenced_gb: 0.001, unique_gb: 0, created_at: '2026-12-28T14:00:00+00:00', kind: body.kind };
      state.snapshots.push(snap);
      return json(200, snap);
    }
    if (path === '/v1/mfs/schedule-cleanup' && method === 'POST') {
      if (state.rejectSchedule) return json(403, { error: 'Refusing to schedule Pinned snapshot for cleanup' });
      return json(200, { zfs_name: body.id, status: 'Pending Cleanup' });
    }
    if (path === '/v1/mfs/compact' && method === 'POST') {
      return json(200, { applied: Boolean(body.apply), completed: false, count: 2, reclaimed_gb: 0.25, snapshots: [] });
    }
    if (path === '/v1/mfs/verify') return json(200, { ok: true, backend: 'openzfs', dataset: 'zroot/moonrise', snapshots_checked: state.snapshots.length });
    if (path === '/v1/terminal/exec' && method === 'POST') {
      return json(200, { exitCode: 0, stdout: `ran:${body.argv.join(' ')}`, stderr: '', user: 'moonrise' });
    }
    return json(404, { error: 'not found' });
  }) as typeof fetch;
  return { fakeFetch, calls };
}

describe('NativeAdapter (native-zfs bridge)', () => {
  it('only probes daemon on localhost HTTP, never file:// or GitHub Pages', () => {
    expect(shouldProbeNativeLocation({ protocol: 'file:', hostname: '' })).toBe(false);
    expect(shouldProbeNativeLocation({ protocol: 'https:', hostname: 'anuraklimsakul46-gif.github.io' })).toBe(false);
    expect(shouldProbeNativeLocation({ protocol: 'http:', hostname: '127.0.0.1' })).toBe(true);
    expect(shouldProbeNativeLocation({ protocol: 'http:', hostname: 'localhost' })).toBe(true);
  });

  it('maps native ZFS status without mixing web-simulated GB numbers', () => {
    const prev = createInitialSystemState(1000).mfs;
    const mapped = mapNativeStatusToMFS({
      container: 'zroot/moonrise', available_gb: 12.345, snapshot_count: 1, pending_cleanup_count: 1, purgeable_unique_gb: 0.067,
      snapshots: [{ zfs_name: 'zroot/moonrise@manual-20261228-134500', label: 'My Snap', status: 'Pending Cleanup', referenced_gb: 1.234, unique_gb: 0.067, created_at: '2026-12-28T14:00:00Z', kind: 'manual', cleanup_at: 1_800_000_100 }],
    }, prev);
    expect(mapped.availableGB).toBe(12.345);
    expect(mapped.container).toBe('zroot/moonrise');
    expect(mapped.snapshots).toHaveLength(1);
    expect(mapped.snapshots[0].id).toBe('zroot/moonrise@manual-20261228-134500');
    expect(mapped.snapshots[0].cleanupAt).toBe(1_800_000_100_000);
    expect(mapped.snapshots[0].kind).toBe('manual');
  });

  it('routes mfs commands and allowlisted local commands to daemon with policy checks', async () => {
    const state = {
      snapshots: [
        { zfs_name: 'zroot/moonrise@update-pinned', id: 'zroot/moonrise@update-pinned', label: 'Pinned', status: 'Pinned', referenced_gb: 0.5, unique_gb: 0.1, created_at: '2026-12-28T14:00:00Z', kind: 'update' },
      ] as Record<string, unknown>[],
      rejectSchedule: true,
    };
    const { fakeFetch, calls } = makeFakeFetch(state);
    const bridge = new NativeBridge('http://127.0.0.1:8765', () => 'secret-token-1234567890123456', fakeFetch);
    const adapter = new NativeAdapter(bridge, { mode: 'native-zfs', daemonUrl: 'http://127.0.0.1:8765', token: 'secret-token-1234567890123456' });

    const st = await adapter.mfsCommand(['status']);
    expect(st.exitCode).toBe(0);
    expect(st.stdout).toContain('native-zfs');
    expect(st.stdout).toContain('11.234 GB');

    const created = await adapter.mfsCommand(['create-snapshot', 'UI Test', '--pinned']);
    expect(created.exitCode).toBe(0);
    expect(created.stdout).toContain('zroot/moonrise@manual-test');
    const post = calls.find(c => c.method === 'POST' && c.path === '/v1/mfs/snapshots')!;
    expect(post.auth).toBe('Bearer secret-token-1234567890123456');
    expect(post.body).toMatchObject({ label: 'UI Test', pinned: true, cleanup_after: null });

    const schedFail = await adapter.mfsCommand(['schedule-cleanup', 'update-pinned', '--after', '0']);
    expect(schedFail.exitCode).toBe(2);
    expect(schedFail.stderr).toContain('Pinned');

    const compactApply = await adapter.mfsCommand(['compact', '--pending-only', '--apply']);
    expect(compactApply.exitCode).toBe(2);
    const compactPreview = await adapter.mfsCommand(['compact', '--pending-only']);
    expect(compactPreview.exitCode).toBe(0);
    expect(compactPreview.stdout).toContain('Dry-run only');
    const compacts = calls.filter(c => c.path === '/v1/mfs/compact');
    expect(compacts).toHaveLength(1);
    expect(compacts[0].body).toMatchObject({ pending_only: true, apply: false });

    const terminalOut = await adapter.execLocal(['zpool', 'list']);
    expect(terminalOut.user).toBe('moonrise');
    expect(terminalOut.stdout).toContain('zpool list');
  });

  it('TerminalEngine.executeAsync delegates in native mode while sync mode stays simulated', async () => {
    const state = { snapshots: [] as Record<string, unknown>[], rejectSchedule: false };
    const { fakeFetch } = makeFakeFetch(state);
    const bridge = new NativeBridge('http://127.0.0.1:8765', () => 'secret-token-1234567890123456', fakeFetch);
    const adapter = new NativeAdapter(bridge, { mode: 'native-zfs', daemonUrl: 'http://127.0.0.1:8765', token: 'secret-token-1234567890123456' });
    const store = new SystemStore(createInitialSystemState(1000), new MemoryRepository());
    const nativeTerm = new TerminalEngine(store, adapter);
    const res = await nativeTerm.executeAsync('mfs status');
    expect(res.stdout).toContain('Mode: native-zfs');
    expect(store.state.mfs.availableGB).toBe(11.234);
    const localRes = await nativeTerm.executeAsync('zpool list');
    expect(localRes.stdout).toContain('ran:zpool list');

    const simStore = new SystemStore(createInitialSystemState(1000), new MemoryRepository());
    const simTerm = new TerminalEngine(simStore);
    expect(simTerm.execute('mfs status').stdout).toContain('184.0 GB');
  });
});
