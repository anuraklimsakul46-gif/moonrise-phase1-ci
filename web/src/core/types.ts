export type SnapshotStatus = 'Pinned' | 'Pending Cleanup' | 'Active';

export interface Snapshot {
  id: string;
  label: string;
  createdAt: string;
  referencedGB: number;
  uniqueGB: number;
  status: SnapshotStatus;
  kind: 'update' | 'rescue' | 'daily' | 'manual';
  cleanupAt?: number;
}

export type OperationIntent =
  | { type: 'snapshot.create'; at: number; label: string; kind: string; cleanupAfterSec?: number; pinned?: boolean; localSnapshotId: string }
  | { type: 'snapshot.scheduleCleanup'; at: number; snapshotId: string; afterSec: number }
  | { type: 'storage.compactPending'; at: number }
  | { type: 'package.install'; at: number; packageId: string; name: string; version: string }
  | { type: 'package.remove'; at: number; packageId: string };

export interface CleanupEvent {
  at: number;
  snapshotId: string;
  reclaimedGB: number;
  message: string;
}

export interface MFSState {
  version: string;
  container: string;
  encrypted: boolean;
  snapshots: Snapshot[];
  availableGB: number;
  sharedOverlapGB: number;
  events: CleanupEvent[];
  lastStatusCheck: number;
}

export type FSNodeType = 'file' | 'directory';

export interface FSNode {
  path: string;
  type: FSNodeType;
  content: string;
  mode: number;
  owner: string;
  modifiedAt: number;
  readOnly?: boolean;
}

export interface PackageManifest {
  id: string;
  name: string;
  version: string;
  publisher: string;
  category: string;
  description: string;
  sizeMB: number;
  architecture: 'arm64' | 'universal';
  color: string;
  entry: string;
  dependencies?: Record<string, string>;
}

export interface MRPackage {
  format: 'MRPackage/1';
  manifest: PackageManifest;
  files: Record<string, string>;
  integrity: string;
}

export interface InstalledPackage {
  manifest: PackageManifest;
  installedAt: number;
  installPath: string;
  integrity: string;
}

export interface SystemState {
  schema: 1;
  mfs: MFSState;
  filesystem: FSNode[];
  installed: InstalledPackage[];
  cwd: string;
  lastExitCode: number;
  installCounter: number;
  operationLog: OperationIntent[];
}

export interface CommandResult {
  stdout: string;
  stderr: string;
  exitCode: number;
}
