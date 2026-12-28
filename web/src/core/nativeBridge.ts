/** Typed client for the native localhost daemon. Used by the VM shell (native-zfs mode). */
export interface NativeSnapshot {
  zfs_name: string;
  label: string;
  status: string;
  referenced_gb: number;
  unique_gb: number;
  created_at: string;
  id?: string;
  kind?: string;
  cleanup_at?: number | null;
  unique_bytes?: number;
}

export interface NativeMFSStatus {
  container: string;
  available_gb: number;
  snapshot_count: number;
  pending_cleanup_count: number;
  purgeable_unique_gb: number;
  snapshots: NativeSnapshot[];
  pool?: {
    pool?: string;
    size_bytes?: number;
    allocated_bytes?: number;
    free_bytes?: number;
    free_decimal_gb?: number;
  };
}

export interface NativeTerminalResult {
  exitCode: number;
  stdout: string;
  stderr: string;
  user: string;
  truncated?: boolean;
}

export interface CompactResult {
  applied: boolean;
  completed: boolean;
  count: number;
  reclaimed_gb: number;
  reclaimed_unique_bytes?: number;
  snapshots: string[];
}

export class NativeHttpError extends Error {
  constructor(public readonly status: number, message: string) { super(message); }
}

export class NativeBridge {
  constructor(
    private readonly baseUrl = 'http://127.0.0.1:8765',
    private readonly tokenProvider: () => string,
    private readonly fetchImpl: typeof fetch = (input, init) => fetch(input, init),
  ) {}

  async available(): Promise<boolean> {
    try { const r = await this.fetchImpl(`${this.baseUrl}/v1/health`); return r.ok; } catch { return false; }
  }

  private async request<T>(path: string, method: 'GET' | 'POST' = 'GET', body?: unknown): Promise<T> {
    const token = this.tokenProvider();
    if (!token) throw new Error('Native bridge token is not configured.');
    const r = await this.fetchImpl(`${this.baseUrl}${path}`, {
      method,
      headers: { Authorization: `Bearer ${token}`, ...(body ? { 'Content-Type': 'application/json' } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
    if (!r.ok) {
      let detail = `HTTP ${r.status}`;
      try { const data = await r.json() as { error?: string }; if (data.error) detail = data.error; } catch { /* ignore non-JSON */ }
      throw new NativeHttpError(r.status, detail);
    }
    return r.json() as Promise<T>;
  }

  status(): Promise<NativeMFSStatus> { return this.request('/v1/mfs/status'); }
  snapshots(): Promise<NativeSnapshot[]> { return this.request('/v1/mfs/snapshots'); }
  verify(): Promise<{ ok: boolean; backend: string; dataset: string; snapshots_checked: number }> { return this.request('/v1/mfs/verify'); }
  compactPreview(): Promise<CompactResult> {
    return this.request('/v1/mfs/compact', 'POST', { pending_only: true, apply: false });
  }
  createSnapshot(input: { label: string; kind?: string; cleanupAfterSec?: number; pinned?: boolean }): Promise<NativeSnapshot> {
    return this.request('/v1/mfs/snapshots', 'POST', {
      label: input.label,
      kind: input.kind ?? 'manual',
      cleanup_after: input.cleanupAfterSec ?? null,
      pinned: Boolean(input.pinned),
    });
  }
  scheduleCleanup(id: string, afterSec: number): Promise<NativeSnapshot> {
    return this.request('/v1/mfs/schedule-cleanup', 'POST', { id, after: afterSec });
  }
  terminalExec(argv: string[]): Promise<NativeTerminalResult> {
    return this.request('/v1/terminal/exec', 'POST', { argv });
  }
}
