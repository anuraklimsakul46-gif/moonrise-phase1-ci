import type { FSNode, InstalledPackage, MFSState, OperationIntent, Snapshot, SystemState } from './types';
import { SEED_SNAPSHOT_IDS } from './mfs';
import { sha256, validateManifest } from './packages';
import { MAX_OPERATION_LOG } from './persistence';

export const STATE_EXPORT_FORMAT = 'moonrise-state-export';
export const STATE_EXPORT_SCHEMA_VERSION = 1;
export const MAX_EXPORT_TEXT_LENGTH = 32 * 1024 * 1024;
export const MAX_EXPORT_NODES = 20_000;
export const PACKAGE_FORMAT_WEB = 'web-json-sha256-mrpackage';
const SNAPSHOT_KINDS = new Set(['update', 'rescue', 'daily', 'manual']);
const SNAPSHOT_STATUSES = new Set(['Pinned', 'Pending Cleanup', 'Active']);
const INTENT_TYPES = new Set(['snapshot.create', 'snapshot.scheduleCleanup', 'storage.compactPending', 'package.install', 'package.remove']);

export interface ExportedFSNode extends FSNode { sha256: string }

export interface StateImportSummary {
  exportedAt: string;
  productLabel: string;
  mode: string;
  fileCount: number;
  directoryCount: number;
  packageCount: number;
  snapshotCount: number;
  intentCount: number;
}

export interface ParsedStateExport {
  state: SystemState;
  summary: StateImportSummary;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/** Strict virtual path check: absolute POSIX path, no traversal, backslashes, empty segments or control chars. */
export function isSafeVirtualPath(path: unknown, allowRoot = true): path is string {
  if (typeof path !== 'string' || !path.startsWith('/') || path.includes('\\') || /[\x00-\x1f\x7f]/.test(path)) return false;
  if (path === '/') return allowRoot;
  const parts = path.slice(1).split('/');
  return parts.every(part => part !== '' && part !== '.' && part !== '..');
}

export async function serializeStateExport(state: SystemState, now = Date.now()): Promise<string> {
  const nodes: ExportedFSNode[] = [];
  for (const node of state.filesystem) {
    nodes.push({ ...node, sha256: await sha256(node.content) });
  }
  const payload = {
    format: STATE_EXPORT_FORMAT,
    schemaVersion: STATE_EXPORT_SCHEMA_VERSION,
    exportedAt: new Date(now).toISOString(),
    source: { app: 'Moonrise', version: '1.0.2', build: '24B61', mode: 'web-simulated', productLabel: 'Moonrise 1.0.2' },
    compatibility: {
      filesystemTarget: 'staging-only',
      filesystemRootMapping: '<staging>/filesystem',
      packageFormat: PACKAGE_FORMAT_WEB,
      nativePackageFormat: 'zip-hmac-sha256-mrpackage',
      nativeCompatible: false,
      snapshotNumbersAreReferenceOnly: true,
    },
    filesystem: { rootMapping: '<staging>/filesystem', nodes },
    packages: { packageFormat: PACKAGE_FORMAT_WEB, nativeCompatible: false, installed: state.installed },
    mfs: {
      ...state.mfs,
      mode: 'web-simulated',
      seedSnapshotIds: [...SEED_SNAPSHOT_IDS],
      snapshots: state.mfs.snapshots,
    },
    operationIntents: state.operationLog ?? [],
    cwd: state.cwd,
    lastExitCode: state.lastExitCode,
    installCounter: state.installCounter,
  };
  return JSON.stringify(payload, null, 2);
}

export async function parseStateExport(text: string): Promise<ParsedStateExport> {
  if (typeof text !== 'string' || text.length === 0) throw new Error('檔案內容為空。');
  if (text.length > MAX_EXPORT_TEXT_LENGTH) throw new Error('JSON 檔案超過 32 MB 上限，已拒絕匯入。');
  let raw: unknown;
  try { raw = JSON.parse(text); } catch { throw new Error('不是有效的 JSON 檔案。'); }
  if (!isRecord(raw) || raw.format !== STATE_EXPORT_FORMAT) throw new Error('這不是 Moonrise 匯出的狀態檔（format 不符）。');
  if (raw.schemaVersion !== STATE_EXPORT_SCHEMA_VERSION) throw new Error(`不支援的 schemaVersion：${String(raw.schemaVersion)}（目前支援 1）。`);
  const source = isRecord(raw.source) ? raw.source : {};
  if (source.mode !== 'web-simulated') throw new Error('來源模式必須標明為 web-simulated。');

  const fsBlock = raw.filesystem;
  if (!isRecord(fsBlock) || !Array.isArray(fsBlock.nodes)) throw new Error('缺少 filesystem.nodes。');
  if (fsBlock.nodes.length > MAX_EXPORT_NODES) throw new Error(`檔案節點超過 ${MAX_EXPORT_NODES} 上限。`);
  const seenPaths = new Set<string>();
  let totalChars = 0;
  const filesystem: FSNode[] = [];
  for (const entry of fsBlock.nodes) {
    if (!isRecord(entry)) throw new Error('filesystem 節點格式錯誤。');
    if (!isSafeVirtualPath(entry.path)) throw new Error(`不安全的虛擬路徑：${String(entry.path)}`);
    if (seenPaths.has(entry.path)) throw new Error(`重複的虛擬路徑：${entry.path}`);
    seenPaths.add(entry.path);
    if (entry.path === '/' && entry.type !== 'directory') throw new Error('根路徑 / 必須是目錄。');
    if (entry.type !== 'file' && entry.type !== 'directory') throw new Error(`未知的節點類型：${String(entry.type)}`);
    if (typeof entry.content !== 'string') throw new Error(`節點 ${entry.path} 的 content 必須是字串。`);
    if (entry.type === 'directory' && entry.content !== '') throw new Error(`目錄 ${entry.path} 不應包含檔案內容。`);
    totalChars += entry.content.length;
    if (totalChars > MAX_EXPORT_TEXT_LENGTH) throw new Error('所有檔案內容總量超過 32 MB 上限。');
    if (typeof entry.sha256 !== 'string' || !/^[0-9a-f]{64}$/i.test(entry.sha256)) throw new Error(`節點 ${entry.path} 缺少有效的 SHA-256。`);
    const actual = await sha256(entry.content);
    if (actual !== entry.sha256.toLowerCase()) throw new Error(`節點 ${entry.path} 的 SHA-256 校驗不符（內容可能被竄改）。`);
    const mode = Number(entry.mode), modifiedAt = Number(entry.modifiedAt);
    if (!Number.isInteger(mode) || mode < 0 || mode > 0o7777) throw new Error(`節點 ${entry.path} 的 mode 無效。`);
    if (!Number.isFinite(modifiedAt) || modifiedAt < 0) throw new Error(`節點 ${entry.path} 的 modifiedAt 無效。`);
    const owner = typeof entry.owner === 'string' && entry.owner ? entry.owner.slice(0, 64) : 'holly';
    const node: FSNode = { path: entry.path, type: entry.type, content: entry.content, mode, owner, modifiedAt };
    if (typeof entry.readOnly === 'boolean') node.readOnly = entry.readOnly;
    filesystem.push(node);
  }
  if (!seenPaths.has('/')) filesystem.push({ path: '/', type: 'directory', content: '', mode: 0o755, owner: 'root', modifiedAt: 0 });

  const pkgBlock = raw.packages;
  if (!isRecord(pkgBlock) || pkgBlock.packageFormat !== PACKAGE_FORMAT_WEB || pkgBlock.nativeCompatible !== false || !Array.isArray(pkgBlock.installed)) {
    throw new Error('packages 區塊格式或 packageFormat 不符。');
  }
  const installed: InstalledPackage[] = [];
  for (const item of pkgBlock.installed) {
    if (!isRecord(item) || !isRecord(item.manifest)) throw new Error('installed 套件資料不完整。');
    const manifest = item.manifest as unknown as InstalledPackage['manifest'];
    const invalid = validateManifest(manifest);
    if (invalid) throw new Error(`套件 manifest 驗證失敗（${String(item.manifest.id)}）：${invalid}`);
    if (!isSafeVirtualPath(item.installPath, false)) throw new Error(`套件安裝路徑不安全：${String(item.installPath)}`);
    if (typeof item.integrity !== 'string' || !item.integrity.startsWith('sha256:')) throw new Error(`套件 ${manifest.id} 缺少 SHA-256 integrity。`);
    installed.push({ manifest, installedAt: Number(item.installedAt) || 0, installPath: item.installPath, integrity: item.integrity });
  }

  const mfsRaw = raw.mfs;
  if (!isRecord(mfsRaw) || !Array.isArray(mfsRaw.snapshots)) throw new Error('缺少 mfs.snapshots。');
  const snapshots: Snapshot[] = mfsRaw.snapshots.map(item => {
    if (!isRecord(item) || typeof item.id !== 'string' || typeof item.label !== 'string' || typeof item.createdAt !== 'string') throw new Error('快照資料欄位不完整。');
    if (typeof item.status !== 'string' || !SNAPSHOT_STATUSES.has(item.status)) throw new Error(`快照 ${item.id} 的狀態無效：${String(item.status)}`);
    if (typeof item.kind !== 'string' || !SNAPSHOT_KINDS.has(item.kind)) throw new Error(`快照 ${item.id} 的 kind 無效：${String(item.kind)}`);
    const ref = Number(item.referencedGB), uniq = Number(item.uniqueGB);
    if (!Number.isFinite(ref) || ref < 0 || !Number.isFinite(uniq) || uniq < 0) throw new Error(`快照 ${item.id} 的容量數字無效。`);
    const snap: Snapshot = { id: item.id, label: item.label, createdAt: item.createdAt, referencedGB: ref, uniqueGB: uniq, status: item.status as Snapshot['status'], kind: item.kind as Snapshot['kind'] };
    if (item.cleanupAt !== undefined && item.cleanupAt !== null) {
      if (!Number.isFinite(Number(item.cleanupAt))) throw new Error(`快照 ${item.id} 的 cleanupAt 無效。`);
      snap.cleanupAt = Number(item.cleanupAt);
    }
    return snap;
  });
  const seedSnapshotIds = Array.isArray(mfsRaw.seedSnapshotIds) && mfsRaw.seedSnapshotIds.every(x => typeof x === 'string')
    ? mfsRaw.seedSnapshotIds as string[] : [...SEED_SNAPSHOT_IDS];
  const mfs: MFSState = {
    version: typeof mfsRaw.version === 'string' ? mfsRaw.version : '4.2.1',
    container: typeof mfsRaw.container === 'string' ? mfsRaw.container : 'disk3',
    encrypted: mfsRaw.encrypted !== false,
    snapshots,
    availableGB: Number.isFinite(Number(mfsRaw.availableGB)) ? Number(mfsRaw.availableGB) : 184,
    sharedOverlapGB: Number.isFinite(Number(mfsRaw.sharedOverlapGB)) ? Number(mfsRaw.sharedOverlapGB) : 2.8,
    events: Array.isArray(mfsRaw.events) ? mfsRaw.events as MFSState['events'] : [],
    lastStatusCheck: Number.isFinite(Number(mfsRaw.lastStatusCheck)) ? Number(mfsRaw.lastStatusCheck) : Date.now(),
  };
  // seedSnapshotIds is preserved in the export envelope for external tools; snapshots already carry the state.

  const rawIntents = Array.isArray(raw.operationIntents) ? raw.operationIntents : [];
  if (rawIntents.length > 5000) throw new Error('operationIntents 筆數超過上限（5000）。');
  for (const intent of rawIntents) {
    if (!isRecord(intent) || typeof intent.type !== 'string' || !INTENT_TYPES.has(intent.type) || !Number.isFinite(Number(intent.at))) {
      throw new Error('operationIntents 含有無效的操作意圖。');
    }
  }
  const operationLog = rawIntents.slice(-MAX_OPERATION_LOG) as unknown as OperationIntent[];
  const cwd = isSafeVirtualPath(raw.cwd, false) ? raw.cwd : '/Users/holly';
  const state: SystemState = {
    schema: 1, mfs, filesystem, installed,
    cwd,
    lastExitCode: typeof raw.lastExitCode === 'number' && Number.isInteger(raw.lastExitCode) ? raw.lastExitCode : 0,
    installCounter: typeof raw.installCounter === 'number' && Number.isInteger(raw.installCounter) ? raw.installCounter : 0,
    operationLog,
  };
  const fileCount = filesystem.filter(n => n.type === 'file').length;
  return {
    state,
    summary: {
      exportedAt: typeof raw.exportedAt === 'string' ? raw.exportedAt : '(未知時間)',
      productLabel: typeof source.productLabel === 'string' ? source.productLabel : 'Moonrise',
      mode: String(source.mode),
      fileCount,
      directoryCount: filesystem.length - fileCount,
      packageCount: installed.length,
      snapshotCount: snapshots.length,
      intentCount: rawIntents.length,
    },
  };
}
