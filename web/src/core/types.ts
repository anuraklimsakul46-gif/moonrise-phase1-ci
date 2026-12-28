export type SnapshotStatus = 'Pinned' | 'Pending Cleanup' | 'Active';

export interface Snapshot {
  id: string;
  label: string;
  createdAt: string;
  referencedGB: number;
  uniqueGB: number;
  status: SnapshotStatus;
  kind: 'update' | 'rescue' | 'daily';
  cleanupAt?: number;
}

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
}

export interface CommandResult {
  stdout: string;
  stderr: string;
  exitCode: number;
}
