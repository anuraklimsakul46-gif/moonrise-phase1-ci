import type { InstalledPackage, MRPackage, PackageManifest } from './types';
import { VirtualFileSystem } from './vfs';

export const PACKAGE_CATALOG: PackageManifest[] = [
  { id: 'stellar', name: 'Stellar Notes', version: '2.4.1', sizeMB: 38.4, category: 'Productivity', description: 'Rich notes with local-first sync', publisher: 'Northlight Labs', architecture: 'universal', color: '#cc6449', entry: 'notes://local' },
  { id: 'pulse', name: 'Pulse Monitor', version: '4.8.0', sizeMB: 21.7, category: 'Developer', description: 'Network and process telemetry', publisher: 'Parallel Works', architecture: 'arm64', color: '#33777a', entry: 'monitor://local' },
  { id: 'lumen', name: 'Lumen Studio', version: '6.2.3', sizeMB: 214.6, category: 'Creativity', description: 'Color-managed photo development · includes archive engine integration', publisher: 'Helio Software', architecture: 'arm64', color: '#736d9e', entry: 'studio://local', dependencies: { archive: '>=1.8.0' } },
  { id: 'relay', name: 'Relay VPN', version: '3.9.5', sizeMB: 16.2, category: 'Utilities', description: 'Encrypted network profiles', publisher: 'Relay Systems', architecture: 'universal', color: '#46669a', entry: 'network://local' },
  { id: 'archive', name: 'Archive Box', version: '1.8.4', sizeMB: 12.9, category: 'Utilities', description: 'Fast archives, disk images and checksums', publisher: 'Kestrel Tools', architecture: 'arm64', color: '#a17a48', entry: 'archive://local' },
  { id: 'kcode', name: 'Kimi Code for Moonrise', version: '1.3.0', sizeMB: 86.2, category: 'Developer', description: 'Workspace tooling with Moonshot AI sign-in · includes telemetry integration', publisher: 'Moonshot AI', architecture: 'arm64', color: '#202e33', entry: 'code://local', dependencies: { pulse: '>=4.5.0' } },
];

export function canonicalPackageData(pkg: Omit<MRPackage, 'integrity'>): string {
  return JSON.stringify({ format: pkg.format, manifest: pkg.manifest, files: Object.fromEntries(Object.entries(pkg.files).sort(([a], [b]) => a.localeCompare(b))) });
}
export async function sha256(text: string): Promise<string> {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text));
  return [...new Uint8Array(digest)].map(b => b.toString(16).padStart(2, '0')).join('');
}
export async function createMRPackage(manifest: PackageManifest, files: Record<string, string>): Promise<MRPackage> {
  const base = { format: 'MRPackage/1' as const, manifest: structuredClone(manifest), files: structuredClone(files) };
  return { ...base, integrity: `sha256:${await sha256(canonicalPackageData(base))}` };
}
export async function createCatalogPackage(id: string): Promise<MRPackage> {
  const manifest = PACKAGE_CATALOG.find(item => item.id === id);
  if (!manifest) throw new Error(`Catalog package not found: ${id}`);
  return createMRPackage(manifest, {
    'Contents/Info.json': JSON.stringify({ name: manifest.name, version: manifest.version, publisher: manifest.publisher, entry: manifest.entry, architecture: manifest.architecture, dependencies: manifest.dependencies || {} }, null, 2),
    'Contents/MoonriseScript.js': `export const packageName = ${JSON.stringify(manifest.name)};\nexport function launch() { return ${JSON.stringify(manifest.entry)}; }\n`,
    'Contents/README.txt': `${manifest.name} ${manifest.version}\nCopyright ${new Date().getFullYear()} ${manifest.publisher}.\n`,
  });
}
export function validateManifest(manifest: PackageManifest): string | null {
  if (!manifest || typeof manifest !== 'object') return 'Missing package manifest.';
  if (!/^[a-z0-9-]{1,64}$/.test(manifest.id)) return 'Invalid package id.';
  if (!manifest.name || manifest.name.length > 80) return 'Invalid package name.';
  if (!/^\d+\.\d+\.\d+(?:-[a-z0-9.]+)?$/i.test(manifest.version)) return 'Version must use semantic versioning.';
  if (!manifest.publisher) return 'Publisher is required.';
  if (!Number.isFinite(manifest.sizeMB) || manifest.sizeMB <= 0) return 'Invalid package size.';
  if (!['arm64', 'universal'].includes(manifest.architecture)) return 'Unsupported package architecture.';
  for (const [id, range] of Object.entries(manifest.dependencies || {})) {
    if (!/^[a-z0-9-]+$/.test(id) || !/^(>=|\^)?\d+\.\d+\.\d+$/.test(range)) return `Invalid dependency declaration: ${id} ${range}`;
  }
  return null;
}
function versionParts(v: string): number[] { return v.split('-')[0].split('.').map(Number); }
export function versionSatisfies(version: string, range: string): boolean {
  const v = versionParts(version), r = versionParts(range.replace(/^(>=|\^)/, ''));
  if (range.startsWith('>=')) return v[0] > r[0] || (v[0] === r[0] && (v[1] > r[1] || (v[1] === r[1] && v[2] >= r[2])));
  if (range.startsWith('^')) return v[0] === r[0] && (v[1] > r[1] || (v[1] === r[1] && v[2] >= r[2]));
  return v.every((n, i) => n === r[i]);
}
export async function verifyPackage(pkg: MRPackage): Promise<void> {
  if (!pkg || pkg.format !== 'MRPackage/1') throw new Error('Unsupported package format.');
  const invalid = validateManifest(pkg.manifest); if (invalid) throw new Error(invalid);
  if (!pkg.files || typeof pkg.files !== 'object' || Array.isArray(pkg.files)) throw new Error('Package payload is missing.');
  for (const path of Object.keys(pkg.files)) if (path.startsWith('/') || path.split('/').includes('..') || path.includes('\\')) throw new Error(`Unsafe package path: ${path}`);
  const expected = `sha256:${await sha256(canonicalPackageData(pkg))}`;
  if (pkg.integrity !== expected) throw new Error('Package integrity check failed: content does not match SHA-256 digest.');
}

export async function installMRPackage(input: unknown, vfs: VirtualFileSystem, installed: InstalledPackage[], now = Date.now()): Promise<InstalledPackage[]> {
  const pkg = input as MRPackage;
  await verifyPackage(pkg);
  // Validate installed dependencies before mutating anything.
  for (const [id, range] of Object.entries(pkg.manifest.dependencies || {})) {
    const dep = installed.find(p => p.manifest.id === id);
    if (dep && !versionSatisfies(dep.manifest.version, range)) throw new Error(`Dependency version conflict: ${id} requires ${range}, found ${dep.manifest.version}.`);
    if (!dep) throw new Error(`Missing dependency: ${id} (${range}). Install it first or use the package resolver.`);
  }
  const manifest = pkg.manifest, installPath = `/Applications/${manifest.name}.app`, next = structuredClone(installed);
  const old = next.find(item => item.manifest.id === manifest.id);
  if (old) {
    const affected = new Set(vfs.nodes.filter(n => n.path === old.installPath || n.path.startsWith(old.installPath + '/')).map(n => n.path));
    vfs.nodes = vfs.nodes.filter(n => !affected.has(n.path));
    next.splice(next.indexOf(old), 1);
  }
  vfs.mkdir(installPath);
  for (const [relative, content] of Object.entries(pkg.files)) {
    const target = `${installPath}/${relative}`, segments = target.split('/'); let current = '';
    for (let i = 0; i < segments.length - 1; i++) { current += (i === 0 ? '' : '/') + segments[i]; if (!vfs.get(current)) vfs.mkdir(current); }
    vfs.writeFile(target, content);
  }
  next.push({ manifest: structuredClone(manifest), installedAt: now, installPath, integrity: pkg.integrity });
  return next;
}

export async function installResolvedPackage(rootId: string, resolve: (id: string) => Promise<MRPackage>, vfs: VirtualFileSystem, installed: InstalledPackage[]): Promise<InstalledPackage[]> {
  const ordered: string[] = [], visiting = new Set<string>(), visited = new Set<string>(), cache = new Map<string, MRPackage>();
  async function visit(id: string): Promise<void> {
    if (visiting.has(id)) throw new Error(`Dependency cycle detected at ${id}.`);
    if (visited.has(id)) return;
    visiting.add(id);
    const pkg = cache.get(id) || await resolve(id); cache.set(id, pkg);
    for (const [depId, range] of Object.entries(pkg.manifest.dependencies || {})) {
      const dep = installed.find(p => p.manifest.id === depId);
      if (!dep || !versionSatisfies(dep.manifest.version, range)) await visit(depId);
    }
    visiting.delete(id); visited.add(id); ordered.push(id);
  }
  await visit(rootId);
  let current = structuredClone(installed);
  for (const id of ordered) {
    const pkg = cache.get(id) || await resolve(id);
    // Ensure the dependency we just installed is visible to the next package.
    if (id === rootId || !current.some(p => p.manifest.id === id)) current = await installMRPackage(pkg, vfs, current);
  }
  return current;
}

export function uninstallPackage(id: string, vfs: VirtualFileSystem, installed: InstalledPackage[]): InstalledPackage[] {
  const item = installed.find(p => p.manifest.id === id);
  if (!item) throw new Error(`Package '${id}' is not installed.`);
  const dependents = installed.filter(other => other.manifest.id !== id && Object.keys(other.manifest.dependencies || {}).includes(id));
  if (dependents.length) throw new Error(`Cannot remove ${id}: required by ${dependents.map(d => d.manifest.name).join(', ')}.`);
  const nextNodes = vfs.nodes.filter(n => n.path !== item.installPath && !n.path.startsWith(item.installPath + '/'));
  vfs.nodes = nextNodes;
  return installed.filter(p => p.manifest.id !== id);
}

export function serializePackage(pkg: MRPackage): Blob { return new Blob([JSON.stringify(pkg, null, 2)], { type: 'application/x-mrpackage' }); }
export function packageFilename(pkg: MRPackage): string { return `${pkg.manifest.name.replace(/[^a-z0-9]+/gi, '-')}-${pkg.manifest.version}.mrpkg`; }
