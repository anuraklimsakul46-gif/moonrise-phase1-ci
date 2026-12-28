import type { CommandResult, OperationIntent, SystemState } from './types';
import { advanceBackgroundMaintenance, createLocalSnapshot, findSnapshot, physicalSnapshotGB, referencedSnapshotGB, scheduleLocalSnapshotCleanup } from './mfs';
import { VirtualFileSystem, basename } from './vfs';
import { appendOperationIntents, SystemStore } from './persistence';
import { uninstallPackage } from './packages';
import type { NativeAdapter } from './nativeAdapter';

const ok = (stdout = ''): CommandResult => ({ stdout: stdout ? stdout + (stdout.endsWith('\n') ? '' : '\n') : '', stderr: '', exitCode: 0 });
const fail = (stderr: string, exitCode = 1): CommandResult => ({ stdout: '', stderr: stderr.endsWith('\n') ? stderr : stderr + '\n', exitCode });

export function tokenize(input: string): string[] {
  const tokens: string[] = []; let current = '', quote: 'single' | 'double' | null = null, started = false;
  for (let i = 0; i < input.length; i++) {
    const ch = input[i];
    if (ch === '\\' && quote !== 'single') { current += input[++i] ?? ''; started = true; continue; }
    if (ch === "'" && quote !== 'double') { quote = quote === 'single' ? null : 'single'; started = true; continue; }
    if (ch === '"' && quote !== 'single') { quote = quote === 'double' ? null : 'double'; started = true; continue; }
    if (/\s/.test(ch) && !quote) { if (started || current) tokens.push(current); current = ''; started = false; continue; }
    current += ch; started = true;
  }
  if (quote) throw new Error('Unterminated quotation mark');
  if (started || current) tokens.push(current);
  return tokens;
}

const LOCAL_BRIDGE_COMMANDS = new Set(['ls', 'cat', 'pwd', 'whoami', 'uname', 'freebsd-version', 'date', 'hostname', 'df', 'du', 'uptime', 'vmstat', 'ps', 'id', 'zpool', 'zfs', 'pkg', 'sysctl']);

export class TerminalEngine {
  constructor(private readonly store: SystemStore, private readonly nativeAdapter: NativeAdapter | null = null) {}

  private commit(state: SystemState): void { this.store.replace(state); }

  /** Async execution path: routes mfs and allowlisted read-only commands to the native daemon in native-zfs mode. */
  async executeAsync(input: string): Promise<CommandResult> {
    if (!this.nativeAdapter) return this.execute(input);
    let args: string[];
    try { args = tokenize(input.trim()); } catch { return this.execute(input); }
    const cmd = args[0];
    if (cmd === 'mfs') {
      const result = await this.nativeAdapter.mfsCommand(args.slice(1));
      try {
        const nextMfs = await this.nativeAdapter.refreshMfs(this.store.state.mfs);
        this.store.update(s => { s.mfs = nextMfs; s.lastExitCode = result.exitCode; });
      } catch { this.store.update(s => { s.lastExitCode = result.exitCode; }); }
      return result;
    }
    if (cmd && LOCAL_BRIDGE_COMMANDS.has(cmd) && !input.includes('>') && !input.includes('|')) {
      try {
        const res = await this.nativeAdapter.execLocal(args);
        const result: CommandResult = { stdout: res.stdout, stderr: res.stderr, exitCode: res.exitCode };
        this.store.update(s => { s.lastExitCode = result.exitCode; });
        return result;
      } catch (error) {
        return fail(`bridge: ${(error as Error).message}`, 1);
      }
    }
    return this.execute(input);
  }
  private withVFS(fn: (vfs: VirtualFileSystem, state: SystemState) => CommandResult): CommandResult {
    const state = structuredClone(this.store.state), vfs = new VirtualFileSystem(state.filesystem, state.cwd);
    const result = fn(vfs, state);
    state.filesystem = vfs.toJSON(); state.cwd = vfs.cwd; state.lastExitCode = result.exitCode;
    this.commit(state);
    return result;
  }

  runNow(): CommandResult {
    const state = structuredClone(this.store.state);
    const result = advanceBackgroundMaintenance(state.mfs, Number.MAX_SAFE_INTEGER);
    state.mfs = result.state; state.lastExitCode = 0; this.commit(state);
    return ok(`Background maintenance completed. Reclaimed ${result.reclaimedGB.toFixed(1)} GB.`);
  }

  execute(input: string): CommandResult {
    let args: string[];
    try { args = tokenize(input.trim()); } catch (error) { return fail(`zsh: ${(error as Error).message}`); }
    if (!args.length) return ok('');
    const command = args[0], rest = args.slice(1);

    if (command === 'command' && rest[0] === '-v') {
      const target = rest[1];
      if (target === 'mfs') return ok('/usr/sbin/mfs');
      if (['ls', 'cat', 'cd', 'echo', 'df', 'pwd', 'sw_vers', 'uname', 'whoami'].includes(target)) return ok(target);
      return fail('', 1);
    }
    if (command === 'which') return rest[0] === 'mfs' ? ok('/usr/sbin/mfs') : fail(`which: ${rest[0]} not found`);
    if (command === 'cd') return this.withVFS((vfs, state) => { try { vfs.chdir(rest[0] || '/Users/holly'); return ok(''); } catch (e) { return fail(`cd: ${(e as Error).message}`); } });
    if (command === 'pwd') return this.withVFS(vfs => ok(vfs.cwd));
    if (command === 'ls') return this.withVFS(vfs => {
      const long = rest.some(x => x.startsWith('-') && x.includes('l'));
      const target = rest.filter(x => !x.startsWith('-'))[0] || vfs.cwd;
      try {
        const nodes = vfs.list(target);
        return ok(nodes.map(n => long ? `${n.type === 'directory' ? 'd' : '-'}${(n.mode & 0o777).toString(8).padStart(3, '0')}  ${n.owner.padEnd(7)} ${String(n.content.length).padStart(8)}  ${basename(n.path)}` : basename(n.path)).join(long ? '\n' : '  '));
      } catch (e) { return fail(`ls: ${(e as Error).message}`); }
    });
    if (command === 'cat') return this.withVFS(vfs => {
      if (!rest.length) return fail('usage: cat file ...');
      const outputs: string[] = [];
      for (const path of rest) { try { outputs.push(vfs.readFile(path).replace(/\n$/, '')); } catch (e) { return fail(`cat: ${(e as Error).message}`); } }
      return ok(outputs.join('\n'));
    });
    if (command === 'echo') {
      const redirectIndex = rest.findIndex(x => x === '>');
      if (redirectIndex >= 0) {
        const target = rest[redirectIndex + 1];
        if (!target) return fail('zsh: parse error near end of file');
        return this.withVFS((vfs) => { try { vfs.writeFile(target, rest.slice(0, redirectIndex).join(' ')); return ok(''); } catch (e) { return fail(`zsh: ${(e as Error).message}`); } });
      }
      return ok(rest.join(' '));
    }
    if (command === 'mkdir') return this.withVFS(vfs => { try { rest.forEach(p => vfs.mkdir(p)); return ok(''); } catch (e) { return fail(`mkdir: ${(e as Error).message}`); } });
    if (command === 'touch') return this.withVFS(vfs => { try { for (const p of rest) if (!vfs.get(p)) vfs.writeFile(p, ''); return ok(''); } catch (e) { return fail(`touch: ${(e as Error).message}`); } });
    if (command === 'rm') return this.withVFS(vfs => { try { const targets = rest.filter(x => !x.startsWith('-')); if (!targets.length) return fail('rm: missing operand'); for (const p of targets) vfs.remove(p); return ok(''); } catch (e) { return fail(`rm: ${(e as Error).message}`); } });
    if (command === 'cp') return this.withVFS(vfs => { try { if (rest.length !== 2) return fail('usage: cp source destination'); vfs.copy(rest[0], rest[1]); return ok(''); } catch (e) { return fail(`cp: ${(e as Error).message}`); } });
    if (command === 'uname') return ok(rest.includes('-a') ? 'Moonrise moonrise.local 24.1.0 Moonrise Kernel Version 24.1.0: Mon Oct 14 21:12:34 PDT 2026; root:mrkernel-11215.41.3~1/RELEASE_ARM64 arm64' : 'Moonrise');
    if (command === 'sw_vers') return ok('ProductName: Moonrise\nProductVersion: 1.0.2\nBuildVersion: 24B61\nManufacturer: Moonshot AI');
    if (command === 'whoami') return ok('holly');
    if (command === 'hostname') return ok('moonrise.local');
    if (command === 'date') return ok(new Date().toString());
    if (command === 'df') {
      const mfs = this.store.state.mfs;
      return ok(`Filesystem      Size   Used  Avail Capacity  Mounted on\n/dev/disk3s1s1  994Gi  ${Math.round(994 - mfs.availableGB)}Gi  ${Math.round(mfs.availableGB)}Gi    ${Math.round((994 - mfs.availableGB) / 994 * 100)}%    /`);
    }
    if (command === 'pkg') return this.pkg(rest);
    if (command === 'mfs') return this.mfs(rest);
    return fail(`zsh: command not found: ${command}`, 127);
  }

  private pkg(args: string[]): CommandResult {
    if (!args.length || args[0] === '--help') return ok('Usage: pkg list-installed\n       pkg info <id>\n       pkg verify <id>\n       pkg remove <id>\n\nPackage installation from local files is available in App Store → Import Package.');
    const state = this.store.state;
    if (args[0] === 'list-installed') {
      if (!state.installed.length) return ok('');
      return ok(state.installed.map(p => `${p.manifest.id}\t${p.manifest.version}\t${p.manifest.name}`).join('\n'));
    }
    if (args[0] === 'remove') {
      return this.withVFS((vfs, mutable) => {
        try {
          const packageId = args[1] || '';
          mutable.installed = uninstallPackage(packageId, vfs, mutable.installed);
          appendOperationIntents(mutable, [{ type: 'package.remove', at: Date.now(), packageId }]);
          return ok(`Removed package: ${packageId}.`);
        } catch (error) { return fail(`pkg: ${(error as Error).message}`, 1); }
      });
    }
    const item = state.installed.find(p => p.manifest.id === args[1]);
    if (!item) return fail(`pkg: package '${args[1] ?? ''}' is not installed`);
    if (args[0] === 'info') return ok(`Name: ${item.manifest.name}\nVersion: ${item.manifest.version}\nPublisher: ${item.manifest.publisher}\nLocation: ${item.installPath}\nIntegrity: ${item.integrity}`);
    if (args[0] === 'verify') return ok(`Verification successful: ${item.manifest.name} (${item.integrity.slice(0, 19)}…)`);
    return fail(`pkg: unknown command: ${args[0]}`);
  }

  private mfs(args: string[]): CommandResult {
    const current = this.store.state.mfs;
    if (!args.length || args.includes('--help') || args[0] === '-h') return ok(`Usage: mfs <command> [options]\n\nManage MFS containers, volumes and local snapshots.\n\nCommands:\n  list-snapshots       List local snapshots on a volume\n  snapshot-info        Show metadata for a snapshot\n  create-snapshot      Create snapshot: mfs create-snapshot <label> [--kind manual] [--cleanup-after sec] [--pinned]\n  schedule-cleanup     Schedule cleanup: mfs schedule-cleanup <id> [--after sec]\n  status               Show container and journal status\n  verify               Verify container metadata\n  compact              Reclaim eligible snapshot extents (--pending-only)\n\nOptions:\n  --help, -h           Show this help message\n  --version            Print MFS utility version\n\nMan pages: man mfs  ·  Moonshot AI MFS Utilities ${current.version}`);
    if (args[0] === '--version') return ok(`mfs ${current.version} (MFSUtilities-842.61)`);
    const sub = args[0];
    if (sub === 'list-snapshots') {
      if (args.length > 2 || (args[1] && args[1].startsWith('-'))) return fail('mfs: invalid option for list-snapshots');
      const lines = current.snapshots.map(s => `${s.id}  ${s.createdAt.slice(0, 10)} ${s.createdAt.slice(11, 19)}  ${s.referencedGB.toFixed(1)} GB  ${s.status}`);
      return ok(['SNAPSHOT ID  CREATED  REFERENCED  STATE', ...lines, '', `${lines.length} snapshots listed on ${args[1] || '/'} (MFS, container ${current.container}).`].join('\n'));
    }
    if (sub === 'snapshot-info') {
      if (!args[1]) return fail('mfs: snapshot-info requires a snapshot identifier');
      const s = findSnapshot(current, args[1]);
      if (!s) return fail(`mfs: snapshot not found: ${args[1]}`, 2);
      return ok(`Snapshot ID: ${s.id}\nKind: ${s.kind}\nCreation Date: ${s.createdAt}\nReferenced Extents: ${s.referencedGB.toFixed(1)} GB\nUnique Extents (estimated): ${s.uniqueGB.toFixed(1)} GB\nState: ${s.status}\nContainer: ${current.container}${s.cleanupAt ? `\nScheduled Cleanup: ${new Date(s.cleanupAt).toISOString()}` : ''}`);
    }
    if (sub === 'status') {
      const pending = current.snapshots.filter(s => s.status === 'Pending Cleanup');
      const purgeable = pending.reduce((sum, s) => sum + s.uniqueGB, 0).toFixed(1);
      return ok(`Container: ${current.container} (MFS)\nEncryption: ${current.encrypted ? 'enabled' : 'disabled'}\nJournaling: enabled (clean)\nSnapshot referenced usage: ${referencedSnapshotGB(current).toFixed(1)} GB\nEstimated physical snapshot usage: ${physicalSnapshotGB(current).toFixed(1)} GB (shared blocks counted once)\nPurgeable unique extents: ${purgeable} GB\nPending cleanup items: ${pending.length}\nAvailable space: ${current.availableGB.toFixed(1)} GB`);
    }
    if (sub === 'verify') return ok(`Verified MFS container ${current.container}: metadata checksums valid, ${current.snapshots.length} snapshots reachable.`);
    if (sub === 'history') return current.events.length ? ok(current.events.map(e => `${new Date(e.at).toISOString()}  +${e.reclaimedGB.toFixed(1)} GB  ${e.snapshotId}`).join('\n')) : ok('No completed snapshot maintenance events recorded.');
    if (sub === 'delete-snapshot' || sub === 'prune') return fail(`mfs: '${sub}' is not a supported public command in MFS Utilities ${current.version}. Use Storage or scheduled maintenance for lifecycle operations.`, 2);
    if (sub === 'create-snapshot') {
      const label = args[1];
      if (!label || label.startsWith('-')) return fail('mfs: create-snapshot requires a label', 1);
      const flagValue = (flag: string): string | undefined => { const i = args.indexOf(flag); return i >= 0 ? args[i + 1] : undefined; };
      const kind = flagValue('--kind') ?? 'manual';
      if (!['update', 'rescue', 'daily', 'manual'].includes(kind)) return fail(`mfs: unsupported snapshot kind: ${kind}`, 1);
      const afterRaw = flagValue('--cleanup-after');
      if (args.includes('--cleanup-after') && (afterRaw === undefined || !/^\d+$/.test(afterRaw))) return fail('mfs: --cleanup-after requires a non-negative integer (seconds)', 1);
      const pinned = args.includes('--pinned');
      try {
        const next = structuredClone(this.store.state), now = Date.now();
        const { state, snapshot } = createLocalSnapshot(next.mfs, label, kind as 'manual' | 'update' | 'rescue' | 'daily', now, {
          pinned, ...(afterRaw !== undefined ? { cleanupAfterMs: Number(afterRaw) * 1000 } : {}),
        });
        next.mfs = state; next.lastExitCode = 0;
        const intent: OperationIntent = { type: 'snapshot.create', at: now, label: snapshot.label, kind, localSnapshotId: snapshot.id, ...(pinned ? { pinned: true } : {}), ...(afterRaw !== undefined ? { cleanupAfterSec: Number(afterRaw) } : {}) };
        appendOperationIntents(next, [intent]);
        this.commit(next);
        return ok(`Created snapshot: ${snapshot.id}\nLabel: ${snapshot.label}\nState: ${snapshot.status}${snapshot.cleanupAt !== undefined ? `\nScheduled Cleanup: ${new Date(snapshot.cleanupAt).toISOString()}` : ''}\nNote: web-simulated snapshot (0.0 GB estimated); export JSON to replay on native mfs.`);
      } catch (error) { return fail(`mfs: ${(error as Error).message}`, 2); }
    }
    if (sub === 'schedule-cleanup') {
      if (!args[1] || args[1].startsWith('-')) return fail('mfs: schedule-cleanup requires a snapshot identifier', 1);
      const afterIdx = args.indexOf('--after');
      const afterRaw = afterIdx >= 0 ? args[afterIdx + 1] : '0';
      if (afterRaw === undefined || !/^\d+$/.test(afterRaw)) return fail('mfs: --after requires a non-negative integer (seconds)', 1);
      try {
        const next = structuredClone(this.store.state), now = Date.now();
        const { state, snapshot } = scheduleLocalSnapshotCleanup(next.mfs, args[1], Number(afterRaw), now);
        next.mfs = state; next.lastExitCode = 0;
        appendOperationIntents(next, [{ type: 'snapshot.scheduleCleanup', at: now, snapshotId: snapshot.id, afterSec: Number(afterRaw) }]);
        this.commit(next);
        return ok(`Scheduled cleanup for ${snapshot.id} in ${afterRaw} second(s).`);
      } catch (error) { return fail(`mfs: ${(error as Error).message}`, 2); }
    }
    if (sub === 'compact') {
      if (args.includes('--dry-run')) {
        const eligible = current.snapshots.filter(s => s.status === 'Pending Cleanup');
        return ok(`Eligible: ${eligible.length} snapshot(s), ${eligible.reduce((s, x) => s + x.uniqueGB, 0).toFixed(1)} GB reclaimable. No changes made.`);
      }
      if (!args.includes('--pending-only')) return fail('mfs: compact requires --pending-only; pinned and active snapshots are protected.', 2);
      const next = structuredClone(this.store.state);
      // Compacting requests maintenance immediately, but only affects due snapshots unless --now is explicitly supplied.
      const now = args.includes('--now') ? Number.MAX_SAFE_INTEGER : Date.now();
      const result = advanceBackgroundMaintenance(next.mfs, now);
      next.mfs = result.state; next.lastExitCode = result.completed ? 0 : 1;
      appendOperationIntents(next, [{ type: 'storage.compactPending', at: Date.now() }]);
      this.commit(next);
      return result.completed ? ok(`Maintenance complete: reclaimed ${result.reclaimedGB.toFixed(1)} GB.`) : fail('mfs: pending cleanup is scheduled but not yet due; use --now only for administrative maintenance.', 1);
    }
    return fail(`mfs: unknown command: ${sub}`);
  }
}
