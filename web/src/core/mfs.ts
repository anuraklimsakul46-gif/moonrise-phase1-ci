import type { MFSState, Snapshot } from './types';

export const INITIAL_AVAILABLE_GB = 184;
export const CLEANUP_DELAY_MS = 90_000;
export const RESCUE_SNAPSHOT_ID = 'com.moonshot.mr.rescue.20261219-031000';
export const UPDATE_SNAPSHOT_ID = 'com.moonshot.mr.update.20261218-094104';
export const DAILY_SNAPSHOT_ID = 'com.moonshot.mr.daily.20261228-061002';
export const SEED_SNAPSHOT_IDS = [UPDATE_SNAPSHOT_ID, RESCUE_SNAPSHOT_ID, DAILY_SNAPSHOT_ID];

export function createInitialMFS(now = Date.now()): MFSState {
  return {
    version: '4.2.1',
    container: 'disk3',
    encrypted: true,
    availableGB: INITIAL_AVAILABLE_GB,
    sharedOverlapGB: 2.8,
    lastStatusCheck: now,
    events: [],
    snapshots: [
      {
        id: 'com.moonshot.mr.update.20261218-094104',
        label: 'Update Recovery', kind: 'update',
        createdAt: '2026-12-18T09:41:04+08:00',
        referencedGB: 11.6, uniqueGB: 7.2, status: 'Pinned',
      },
      {
        id: RESCUE_SNAPSHOT_ID, label: 'Rescue Snapshot', kind: 'rescue',
        createdAt: '2026-12-19T03:10:00+08:00',
        referencedGB: 8.9, uniqueGB: 6.4, status: 'Pending Cleanup',
        cleanupAt: now + CLEANUP_DELAY_MS,
      },
      {
        id: 'com.moonshot.mr.daily.20261228-061002', label: 'Daily Snapshot', kind: 'daily',
        createdAt: '2026-12-28T06:10:02+08:00',
        referencedGB: 4.7, uniqueGB: 2.1, status: 'Active',
      },
    ],
  };
}

export function referencedSnapshotGB(mfs: MFSState): number {
  return round1(mfs.snapshots.reduce((sum, snapshot) => sum + snapshot.referencedGB, 0));
}

/** Physical allocation is lower than the sum of referenced sizes because snapshots share blocks. */
export function physicalSnapshotGB(mfs: MFSState): number {
  if (!mfs.snapshots.length) return 0;
  const overlap = mfs.snapshots.length > 1 ? mfs.sharedOverlapGB : 0;
  return round1(Math.max(0, referencedSnapshotGB(mfs) - overlap));
}

export interface CleanupResult {
  state: MFSState;
  completed: boolean;
  reclaimedGB: number;
}

/** Advances due maintenance tasks idempotently. Pinned and active snapshots are never reclaimed. */
export function advanceBackgroundMaintenance(input: MFSState, now = Date.now()): CleanupResult {
  const due = input.snapshots.filter(s => s.status === 'Pending Cleanup' && s.cleanupAt !== undefined && s.cleanupAt <= now);
  if (!due.length) return { state: { ...input, lastStatusCheck: now }, completed: false, reclaimedGB: 0 };
  const dueIds = new Set(due.map(s => s.id));
  const reclaimedGB = round1(due.reduce((sum, s) => sum + s.uniqueGB, 0));
  const events = [
    ...input.events,
    ...due.map(s => ({ at: now, snapshotId: s.id, reclaimedGB: s.uniqueGB, message: `Reclaimed ${s.uniqueGB.toFixed(1)} GB of unique extents from ${s.id}` })),
  ];
  return {
    state: {
      ...input,
      snapshots: input.snapshots.filter(s => !dueIds.has(s.id)),
      availableGB: round1(input.availableGB + reclaimedGB),
      events,
      lastStatusCheck: now,
    },
    completed: true,
    reclaimedGB,
  };
}

export function formatTimestamp(iso: string): { date: string; time: string } {
  const d = new Date(iso);
  const parts = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Asia/Hong_Kong', day: '2-digit', month: 'short', year: 'numeric',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
  }).formatToParts(d).reduce<Record<string, string>>((acc, p) => { acc[p.type] = p.value; return acc; }, {});
  return { date: `${parts.day} ${parts.month} ${parts.year}`, time: `${parts.hour}:${parts.minute}:${parts.second}` };
}

export function findSnapshot(mfs: MFSState, id: string): Snapshot | undefined {
  return mfs.snapshots.find(s => s.id === id || s.id.endsWith(id) || (id.length >= 4 && s.id.includes(`.${id}.`)));
}

export interface CreateLocalSnapshotOptions {
  cleanupAfterMs?: number;
  pinned?: boolean;
}

/** Creates a simulated local snapshot. Fresh snapshots start with 0 unique GB (web-simulated). */
export function createLocalSnapshot(
  mfs: MFSState,
  label: string,
  kind: Snapshot['kind'] = 'manual',
  now = Date.now(),
  options: CreateLocalSnapshotOptions = {},
): { state: MFSState; snapshot: Snapshot } {
  const trimmed = label.trim();
  if (!trimmed || trimmed.length > 120 || /[\x00-\x1f]/.test(trimmed)) throw new Error('Snapshot label must be 1–120 printable characters.');
  if (options.pinned && options.cleanupAfterMs !== undefined) throw new Error('Pinned snapshots cannot have a cleanup schedule.');
  if (options.cleanupAfterMs !== undefined && (!Number.isFinite(options.cleanupAfterMs) || options.cleanupAfterMs < 0)) {
    throw new Error('cleanupAfterMs must be a non-negative number.');
  }
  const baseId = `com.moonshot.mr.${kind === 'manual' ? 'manual' : kind}.${new Date(now).toISOString().replace(/[-:]/g, '').slice(0, 15)}`;
  let id = baseId, suffix = 2;
  while (mfs.snapshots.some(s => s.id === id)) id = `${baseId}-${suffix++}`;
  const snapshot: Snapshot = {
    id, label: trimmed, kind, createdAt: new Date(now).toISOString(),
    referencedGB: 0, uniqueGB: 0,
    status: options.pinned ? 'Pinned' : options.cleanupAfterMs !== undefined ? 'Pending Cleanup' : 'Active',
    ...(options.cleanupAfterMs !== undefined && !options.pinned ? { cleanupAt: now + options.cleanupAfterMs } : {}),
  };
  return { state: { ...mfs, snapshots: [...mfs.snapshots, snapshot], lastStatusCheck: now }, snapshot };
}

export function scheduleLocalSnapshotCleanup(mfs: MFSState, identifier: string, afterSec: number, now = Date.now()): { state: MFSState; snapshot: Snapshot } {
  const target = findSnapshot(mfs, identifier);
  if (!target) throw new Error(`snapshot not found: ${identifier}`);
  if (target.status === 'Pinned') throw new Error(`Refusing to schedule Pinned snapshot for cleanup: ${target.id}`);
  if (!Number.isFinite(afterSec) || afterSec < 0) throw new Error('Cleanup delay must be a non-negative number of seconds.');
  const snapshot: Snapshot = { ...target, status: 'Pending Cleanup', cleanupAt: now + Math.round(afterSec * 1000) };
  return { state: { ...mfs, snapshots: mfs.snapshots.map(s => s.id === target.id ? snapshot : s), lastStatusCheck: now }, snapshot };
}

function round1(n: number): number { return Math.round(n * 10) / 10; }
