import type { CommandResult, MFSState, Snapshot, SnapshotStatus } from './types';
import { NativeBridge, NativeHttpError, type CompactResult, type NativeMFSStatus, type NativeSnapshot, type NativeTerminalResult } from './nativeBridge';

export type RuntimeMode = 'web-simulated' | 'native-zfs';

export interface VmRuntimeConfig {
  mode: 'native-zfs';
  daemonUrl: string;
  token: string;
  dataset?: string;
  version?: string;
  build?: string;
  productLabel?: string;
}

export interface NativePoolSummary {
  sizeGB: number;
  allocGB: number;
  freeGB: number;
}

const ok = (stdout: string): CommandResult => ({ stdout: stdout.endsWith('\n') ? stdout : stdout + '\n', stderr: '', exitCode: 0 });
const fail = (stderr: string, exitCode = 1): CommandResult => ({ stdout: '', stderr: stderr.endsWith('\n') ? stderr : stderr + '\n', exitCode });

/** Only probe the native daemon when the page itself is served from the VM's localhost web server. */
export function shouldProbeNativeLocation(loc: { protocol: string; hostname: string }): boolean {
  if (loc.protocol === 'file:') return false;
  return loc.hostname === '127.0.0.1' || loc.hostname === 'localhost';
}

function mapStatus(value: string): SnapshotStatus {
  if (value === 'Pinned') return 'Pinned';
  if (value === 'Pending Cleanup') return 'Pending Cleanup';
  return 'Active';
}

function mapKind(value: string | undefined): Snapshot['kind'] {
  return value === 'update' || value === 'rescue' || value === 'daily' ? value : 'manual';
}

/** Converts real native ZFS status into the UI's MFSState shape without mixing in simulated GB numbers. */
export function mapNativeStatusToMFS(status: NativeMFSStatus, previous: MFSState): MFSState {
  const snapshots: Snapshot[] = status.snapshots.map((s: NativeSnapshot) => {
    const snap: Snapshot = {
      id: s.zfs_name,
      label: s.label || s.zfs_name.split('@')[1] || s.zfs_name,
      createdAt: s.created_at,
      referencedGB: s.referenced_gb,
      uniqueGB: s.unique_gb,
      status: mapStatus(s.status),
      kind: mapKind(s.kind),
    };
    if (typeof s.cleanup_at === 'number' && Number.isFinite(s.cleanup_at)) snap.cleanupAt = s.cleanup_at * 1000;
    return snap;
  });
  return {
    version: previous.version || '4.2.1',
    container: status.container,
    encrypted: previous.encrypted,
    availableGB: status.available_gb,
    sharedOverlapGB: 0,
    events: previous.events ?? [],
    lastStatusCheck: Date.now(),
    snapshots,
  };
}

export class NativeAdapter {
  readonly mode: RuntimeMode = 'native-zfs';
  poolInfo: NativePoolSummary | null = null;
  hostInfo: { ramGB?: number; release?: string } = {};

  constructor(public readonly bridge: NativeBridge, public readonly config: VmRuntimeConfig) {}

  async loadHostInfo(): Promise<void> {
    try {
      const [mem, rel] = await Promise.all([this.bridge.terminalExec(['sysctl', '-n', 'hw.physmem']), this.bridge.terminalExec(['freebsd-version'])]);
      const bytes = Number(mem.stdout.trim());
      if (mem.exitCode === 0 && Number.isFinite(bytes) && bytes > 0) this.hostInfo.ramGB = bytes / (1024 ** 3);
      if (rel.exitCode === 0 && rel.stdout.trim()) this.hostInfo.release = rel.stdout.trim();
    } catch { /* informational only */ }
  }

  static async detect(): Promise<NativeAdapter | null> {
    if (typeof window === 'undefined' || !shouldProbeNativeLocation(window.location)) return null;
    if (new URLSearchParams(window.location.search).get('web-simulated') === '1') return null;
    try {
      const r = await fetch('/moonrise-vm-config.json', { cache: 'no-store', signal: AbortSignal.timeout(2500) });
      if (!r.ok) return null;
      const cfg = await r.json() as Partial<VmRuntimeConfig>;
      if (cfg.mode !== 'native-zfs' || typeof cfg.token !== 'string' || cfg.token.length < 24 || typeof cfg.daemonUrl !== 'string') return null;
      const daemonUrl = new URL(cfg.daemonUrl);
      if ((daemonUrl.hostname !== '127.0.0.1' && daemonUrl.hostname !== 'localhost') || daemonUrl.protocol !== 'http:') return null;
      const bridge = new NativeBridge(cfg.daemonUrl.replace(/\/$/, ''), () => cfg.token as string);
      // Daemon may still be starting when X/Chromium launches; retry briefly before giving up.
      let up = await bridge.available();
      for (let i = 0; i < 20 && !up; i++) {
        await new Promise(resolve => setTimeout(resolve, 1000));
        up = await bridge.available();
      }
      if (!up) return null;
      return new NativeAdapter(bridge, { ...(cfg as VmRuntimeConfig), daemonUrl: cfg.daemonUrl.replace(/\/$/, '') });
    } catch {
      return null;
    }
  }

  async refreshMfs(current: MFSState): Promise<MFSState> {
    const status = await this.bridge.status();
    if (status.pool) {
      const p = status.pool;
      this.poolInfo = {
        sizeGB: p.size_bytes !== undefined ? p.size_bytes / 1_000_000_000 : 0,
        allocGB: p.allocated_bytes !== undefined ? p.allocated_bytes / 1_000_000_000 : 0,
        freeGB: p.free_decimal_gb ?? (p.free_bytes !== undefined ? p.free_bytes / 1_000_000_000 : status.available_gb),
      };
    } else {
      this.poolInfo = null;
    }
    return mapNativeStatusToMFS(status, current);
  }

  createSnapshot(input: { label: string; kind?: string; cleanupAfterSec?: number; pinned?: boolean }): Promise<NativeSnapshot> {
    return this.bridge.createSnapshot(input);
  }
  scheduleCleanup(id: string, afterSec: number): Promise<NativeSnapshot> {
    return this.bridge.scheduleCleanup(id, afterSec);
  }
  compactPreview(): Promise<CompactResult> { return this.bridge.compactPreview(); }
  verify(): Promise<{ ok: boolean; backend: string; dataset: string; snapshots_checked: number }> { return this.bridge.verify(); }
  execLocal(argv: string[]): Promise<NativeTerminalResult> { return this.bridge.terminalExec(argv); }

  /** Native `mfs` terminal commands backed by /v1/mfs/* instead of simulated IndexedDB state. */
  async mfsCommand(args: string[]): Promise<CommandResult> {
    if (!args.length || args.includes('--help') || args[0] === '-h') {
      return ok('Usage (native-zfs mode): mfs <command> [options]\n\nCommands:\n  status              Show real OpenZFS pool & MFS snapshot status\n  list-snapshots      List real ZFS snapshots on the MFS dataset\n  snapshot-info <id>  Show real snapshot details\n  create-snapshot <label> [--kind manual] [--cleanup-after sec] [--pinned]\n  schedule-cleanup <id> [--after sec]\n  compact --pending-only  Dry-run preview only (HTTP apply disabled by policy)\n  verify              Verify native dataset and registry');
    }
    const sub = args[0];
    if (sub === '--version') return ok('mfs 4.2.1 (native-zfs, Moonrise localhost daemon bridge)');
    try {
      if (sub === 'status') {
        const s = await this.bridge.status();
        const poolSize = s.pool?.size_bytes !== undefined ? `${(s.pool.size_bytes / 1_000_000_000).toFixed(2)} GB` : (this.poolInfo ? `${this.poolInfo.sizeGB.toFixed(2)} GB` : s.container);
        const poolDesc = `pool size ${poolSize}`;
        return ok(`Mode: native-zfs (real OpenZFS)\nContainer (dataset): ${s.container}\nPool capacity reference: ${poolDesc}\nSnapshots: ${s.snapshot_count} (pending cleanup: ${s.pending_cleanup_count})\nPurgeable unique extents (live ZFS used): ${s.purgeable_unique_gb.toFixed(3)} GB\nPool free (available): ${s.available_gb.toFixed(3)} GB`);
      }
      if (sub === 'list-snapshots') {
        if (args[1] && args[1].startsWith('-')) return fail('mfs: invalid option for list-snapshots');
        const s = await this.bridge.status();
        const lines = s.snapshots.map(x => `${x.zfs_name}  ${x.referenced_gb.toFixed(3)} GB ref  ${x.unique_gb.toFixed(3)} GB unique  ${x.status}`);
        return ok(['ZFS SNAPSHOT NAME  REFERENCED  UNIQUE  STATE', ...lines, '', `${lines.length} native snapshots on dataset ${s.container}.`].join('\n'));
      }
      if (sub === 'snapshot-info') {
        if (!args[1]) return fail('mfs: snapshot-info requires a snapshot identifier');
        const s = await this.bridge.status();
        const found = s.snapshots.find(x => x.zfs_name === args[1] || x.id === args[1]) || s.snapshots.find(x => args[1].length >= 3 && (x.zfs_name.includes(args[1]) || x.label.includes(args[1])));
        if (!found) return fail(`mfs: snapshot not found: ${args[1]}`, 2);
        return ok(`Snapshot: ${found.zfs_name}\nLabel: ${found.label}\nKind: ${found.kind ?? 'manual'}\nCreated: ${found.created_at}\nReferenced: ${found.referenced_gb.toFixed(3)} GB\nUnique (live ZFS used): ${found.unique_gb.toFixed(3)} GB\nState: ${found.status}${found.cleanup_at ? `\nCleanup at (unix): ${found.cleanup_at}` : ''}`);
      }
      if (sub === 'create-snapshot') {
        const label = args[1];
        if (!label || label.startsWith('-')) return fail('mfs: create-snapshot requires a label');
        const flagVal = (flag: string): string | undefined => { const i = args.indexOf(flag); return i >= 0 ? args[i + 1] : undefined; };
        const kind = flagVal('--kind') ?? 'manual';
        const afterRaw = flagVal('--cleanup-after');
        if (args.includes('--cleanup-after') && (afterRaw === undefined || !/^\d+$/.test(afterRaw))) return fail('mfs: --cleanup-after requires non-negative integer seconds');
        const pinned = args.includes('--pinned');
        if (pinned && afterRaw !== undefined) return fail('mfs: Pinned snapshots cannot have a cleanup_after schedule.', 2);
        const created = await this.createSnapshot({ label, kind, pinned, ...(afterRaw !== undefined ? { cleanupAfterSec: Number(afterRaw) } : {}) });
        return ok(`Created native ZFS snapshot: ${created.zfs_name}\nLabel: ${created.label}\nState: ${created.status}`);
      }
      if (sub === 'schedule-cleanup') {
        if (!args[1] || args[1].startsWith('-')) return fail('mfs: schedule-cleanup requires a snapshot identifier');
        const idx = args.indexOf('--after');
        const afterRaw = idx >= 0 ? args[idx + 1] : '0';
        if (!afterRaw || !/^\d+$/.test(afterRaw)) return fail('mfs: --after requires non-negative integer seconds');
        const res = await this.scheduleCleanup(args[1], Number(afterRaw));
        return ok(`Scheduled native cleanup for ${res.zfs_name} in ${afterRaw} second(s).`);
      }
      if (sub === 'compact') {
        if (args.includes('--apply')) {
          return fail('mfs: HTTP compact --apply is disabled in VM policy. Scheduled maintenance handles due snapshots; HTTP compact only previews.', 2);
        }
        if (!args.includes('--pending-only') && !args.includes('--dry-run')) {
          return fail('mfs: compact requires --pending-only (dry-run preview).', 2);
        }
        const preview = await this.compactPreview();
        return ok(`Dry-run only (applied=false): ${preview.count} due snapshot(s), estimated ${preview.reclaimed_gb.toFixed(3)} GB unique reclaimable.\nNo ZFS snapshot was deleted by this request. Background maintenance service handles scheduled cleanup.`);
      }
      if (sub === 'verify') {
        const v = await this.verify();
        return ok(`Verified ${v.backend} dataset ${v.dataset}: ok=${v.ok}, snapshots_checked=${v.snapshots_checked}.`);
      }
      return fail(`mfs: unknown or disallowed native command: ${sub}`);
    } catch (error) {
      if (error instanceof NativeHttpError && error.status === 403) return fail(`mfs: permission policy rejected operation: ${error.message}`, 2);
      return fail(`mfs: ${(error as Error).message}`, 1);
    }
  }
}
