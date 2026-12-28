import { describe, expect, it } from 'vitest';
import { advanceBackgroundMaintenance, createInitialMFS, physicalSnapshotGB, referencedSnapshotGB, RESCUE_SNAPSHOT_ID } from '../src/core/mfs';

describe('MFS snapshot accounting and lifecycle', () => {
  it('separates referenced, physical and unique reclaimable capacities', () => {
    const mfs = createInitialMFS(1000);
    expect(referencedSnapshotGB(mfs)).toBe(25.2);
    expect(physicalSnapshotGB(mfs)).toBe(22.4);
    expect(mfs.snapshots.find(s => s.id === RESCUE_SNAPSHOT_ID)?.uniqueGB).toBe(6.4);
  });

  it('does not reclaim pending cleanup before its deadline', () => {
    const mfs = createInitialMFS(1000);
    const result = advanceBackgroundMaintenance(mfs, 1000 + 89_999);
    expect(result.completed).toBe(false);
    expect(result.state.snapshots).toHaveLength(3);
    expect(result.state.availableGB).toBe(184);
  });

  it('reclaims only unique extents once and never removes pinned or active snapshots', () => {
    const mfs = createInitialMFS(1000);
    const first = advanceBackgroundMaintenance(mfs, 1000 + 90_000);
    expect(first.completed).toBe(true);
    expect(first.reclaimedGB).toBe(6.4);
    expect(first.state.availableGB).toBe(190.4);
    expect(first.state.snapshots).toHaveLength(2);
    expect(first.state.snapshots.map(s => s.status)).toEqual(['Pinned', 'Active']);
    const second = advanceBackgroundMaintenance(first.state, 1000 + 120_000);
    expect(second.completed).toBe(false);
    expect(second.state.availableGB).toBe(190.4);
    expect(second.state.events).toHaveLength(1);
  });
});
