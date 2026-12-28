import type { MFSState, Snapshot } from './types';

export const INITIAL_AVAILABLE_GB = 184;
export const CLEANUP_DELAY_MS = 90_000;
export const RESCUE_SNAPSHOT_ID = 'com.moonshot.mr.rescue.20261219-031000';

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

function round1(n: number): number { return Math.round(n * 10) / 10; }
