import type { OperationIntent, SystemState } from './types';
import { createInitialMFS } from './mfs';
import { initialFilesystem } from './vfs';

export const MAX_OPERATION_LOG = 500;

export function appendOperationIntents(state: SystemState, intents: OperationIntent[]): void {
  state.operationLog = [...(state.operationLog ?? []), ...intents].slice(-MAX_OPERATION_LOG);
}

export interface StateRepository {
  load(): Promise<SystemState | null>;
  save(state: SystemState): Promise<void>;
}

export function createInitialSystemState(now = Date.now()): SystemState {
  return { schema: 1, mfs: createInitialMFS(now), filesystem: initialFilesystem(), installed: [], cwd: '/Users/holly', lastExitCode: 0, installCounter: 0, operationLog: [] };
}

export class MemoryRepository implements StateRepository {
  value: SystemState | null;
  constructor(value: SystemState | null = null) { this.value = value; }
  async load(): Promise<SystemState | null> { return this.value ? structuredClone(this.value) : null; }
  async save(state: SystemState): Promise<void> { this.value = structuredClone(state); }
}

export class IndexedDBRepository implements StateRepository {
  constructor(private readonly dbName = 'moonrise-os', private readonly storeName = 'system') {}
  private open(): Promise<IDBDatabase> {
    return new Promise((resolve, reject) => {
      const request = indexedDB.open(this.dbName, 1);
      request.onupgradeneeded = () => { if (!request.result.objectStoreNames.contains(this.storeName)) request.result.createObjectStore(this.storeName); };
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error ?? new Error('IndexedDB open failed'));
    });
  }
  async load(): Promise<SystemState | null> {
    try {
      const db = await this.open();
      return await new Promise<SystemState | null>((resolve, reject) => {
        const tx = db.transaction(this.storeName, 'readonly'), req = tx.objectStore(this.storeName).get('state-v1');
        req.onsuccess = () => resolve((req.result as SystemState | undefined) ?? null);
        req.onerror = () => reject(req.error);
      });
    } catch { return null; }
  }
  async save(state: SystemState): Promise<void> {
    try {
      const db = await this.open();
      await new Promise<void>((resolve, reject) => {
        const tx = db.transaction(this.storeName, 'readwrite'); tx.objectStore(this.storeName).put(structuredClone(state), 'state-v1');
        tx.oncomplete = () => resolve(); tx.onerror = () => reject(tx.error);
      });
    } catch { /* UI remains functional in privacy modes without IndexedDB. */ }
  }
}

export class SystemStore {
  private listeners = new Set<(state: SystemState) => void>();
  private saveTimer?: ReturnType<typeof setTimeout>;
  constructor(public state: SystemState, private readonly repository: StateRepository) {}

  static async create(repository: StateRepository = new IndexedDBRepository()): Promise<SystemStore> {
    const saved = await repository.load();
    const base = createInitialSystemState();
    const state: SystemState = saved?.schema === 1 ? {
      ...base, ...saved,
      mfs: { ...base.mfs, ...saved.mfs },
      filesystem: saved.filesystem?.length ? saved.filesystem : base.filesystem,
      installed: saved.installed ?? [],
      operationLog: saved.operationLog ?? [],
    } : base;
    return new SystemStore(state, repository);
  }

  subscribe(listener: (state: SystemState) => void): () => void { this.listeners.add(listener); return () => this.listeners.delete(listener); }
  replace(state: SystemState): void { this.state = state; void this.persist(); this.emit(); }
  update(mutator: (draft: SystemState) => void): void { const draft = structuredClone(this.state); mutator(draft); this.state = draft; void this.persist(); this.emit(); }
  private emit(): void { for (const listener of this.listeners) listener(this.state); }
  private persist(): void {
    clearTimeout(this.saveTimer);
    this.saveTimer = setTimeout(() => { void this.repository.save(this.state); }, 40);
  }
  async flush(): Promise<void> { clearTimeout(this.saveTimer); await this.repository.save(this.state); }
}
