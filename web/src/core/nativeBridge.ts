/** Typed client for the native localhost daemon. Used by the VM shell after integration. */
export interface NativeSnapshot {
  zfs_name: string;
  label: string;
  status: string;
  referenced_gb: number;
  unique_gb: number;
  created_at: string;
}
export interface NativeMFSStatus {
  container: string;
  available_gb: number;
  snapshot_count: number;
  pending_cleanup_count: number;
  purgeable_unique_gb: number;
  snapshots: NativeSnapshot[];
}

export class NativeBridge {
  constructor(private readonly baseUrl = 'http://127.0.0.1:8765', private readonly tokenProvider: () => string) {}

  async available(): Promise<boolean> {
    try { const r = await fetch(`${this.baseUrl}/v1/health`); return r.ok; } catch { return false; }
  }
  private async request<T>(path: string, method: 'GET' | 'POST' = 'GET', body?: unknown): Promise<T> {
    const token = this.tokenProvider();
    if (!token) throw new Error('Native bridge token is not configured.');
    const r = await fetch(`${this.baseUrl}${path}`, {
      method,
      headers: { Authorization: `Bearer ${token}`, ...(body ? { 'Content-Type': 'application/json' } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
    if (!r.ok) throw new Error(`Native bridge returned HTTP ${r.status}`);
    return r.json() as Promise<T>;
  }
  status(): Promise<NativeMFSStatus> { return this.request('/v1/mfs/status'); }
  compactPreview(): Promise<{ reclaimed_gb: number }> {
    return this.request('/v1/mfs/compact', 'POST', { pending_only: true, apply: false });
  }
}
