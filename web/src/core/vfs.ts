import type { FSNode } from './types';

const BASE_TIME = new Date('2026-12-28T18:30:00+08:00').getTime();

export function normalizePath(path: string, cwd = '/Users/holly'): string {
  if (!path) return cwd;
  const raw = path.startsWith('/') ? path : `${cwd}/${path}`;
  const parts: string[] = [];
  for (const part of raw.split('/')) {
    if (!part || part === '.') continue;
    if (part === '..') parts.pop(); else parts.push(part);
  }
  return '/' + parts.join('/');
}

export function parentPath(path: string): string {
  const normalized = normalizePath(path);
  if (normalized === '/') return '/';
  const index = normalized.lastIndexOf('/');
  return index === 0 ? '/' : normalized.slice(0, index);
}

export function basename(path: string): string { return normalizePath(path).split('/').pop() || '/'; }

export function initialFilesystem(): FSNode[] {
  const dirs = ['/', '/Applications', '/System', '/System/Library', '/Users', '/Users/holly', '/Users/holly/Desktop', '/Users/holly/Library', '/Users/holly/Library/Caches', '/Library', '/tmp', '/Volumes'];
  const nodes: FSNode[] = dirs.map(path => ({ path, type: 'directory', content: '', mode: 0o755, owner: path.startsWith('/Users/holly') ? 'holly' : 'root', modifiedAt: BASE_TIME, readOnly: path.startsWith('/System') }));
  const files: Array<[string, string, boolean?]> = [
    ['/etc/moonrise-release', 'Moonrise 1.0.2 (Moonshot AI)\nBuild: 24B61\nDistribution channel: release\n'],
    ['/etc/passwd', 'root:*:0:0:System Administrator:/var/root:/bin/mrsh\nholly:*:501:20:Holly:/Users/holly:/bin/zsh\n'],
    ['/Users/holly/Desktop/Release Notes.txt', 'Moonrise 1.0.2 (Build 24B61)\nMoonshot AI release notes.'],
    ['/Users/holly/Library/Caches/software-update-20261228.mrpkg.partial', 'x'.repeat(16000)],
  ];
  for (const [path, content, ro] of files) {
    nodes.push({ path, type: 'file', content, mode: ro ? 0o444 : 0o644, owner: path.startsWith('/Users/holly') ? 'holly' : 'root', modifiedAt: BASE_TIME, readOnly: ro || path.startsWith('/etc') || path.startsWith('/System') });
  }
  return nodes;
}

export class VirtualFileSystem {
  nodes: FSNode[];
  cwd: string;
  constructor(nodes: FSNode[], cwd = '/Users/holly') { this.nodes = structuredClone(nodes); this.cwd = cwd; }

  get(path: string): FSNode | undefined { const p = normalizePath(path, this.cwd); return this.nodes.find(n => n.path === p); }

  list(path = this.cwd): FSNode[] {
    const p = normalizePath(path, this.cwd);
    if (!this.get(p)) throw new Error(`${p}: No such file or directory`);
    const prefix = p === '/' ? '/' : p + '/';
    return this.nodes.filter(n => n.path.startsWith(prefix) && !n.path.slice(prefix.length).includes('/')).sort((a, b) => a.path.localeCompare(b.path));
  }

  readFile(path: string): string {
    const n = this.get(path);
    if (!n) throw new Error(`${path}: No such file or directory`);
    if (n.type !== 'file') throw new Error(`${path}: Is a directory`);
    if (!(n.mode & 0o444)) throw new Error(`${path}: Permission denied`);
    return n.content;
  }

  writeFile(path: string, content: string): FSNode {
    const p = normalizePath(path, this.cwd), parent = this.get(parentPath(p));
    if (!parent) throw new Error(`${path}: No such file or directory`);
    if (parent.readOnly || !(parent.mode & 0o222)) throw new Error(`${path}: Read-only file system`);
    const old = this.get(p);
    if (old?.type === 'directory') throw new Error(`${path}: Is a directory`);
    if (old?.readOnly) throw new Error(`${path}: Read-only file system`);
    const node: FSNode = { path: p, type: 'file', content, mode: old?.mode ?? 0o644, owner: old?.owner ?? 'holly', modifiedAt: Date.now() };
    this.nodes = old ? this.nodes.map(n => n.path === p ? node : n) : [...this.nodes, node];
    return node;
  }

  mkdir(path: string): FSNode {
    const p = normalizePath(path, this.cwd), parent = this.get(parentPath(p));
    if (!parent) throw new Error(`${path}: Parent directory does not exist`);
    if (parent.readOnly) throw new Error(`${path}: Read-only file system`);
    if (this.get(p)) throw new Error(`${path}: File exists`);
    const node: FSNode = { path: p, type: 'directory', content: '', mode: 0o755, owner: 'holly', modifiedAt: Date.now() };
    this.nodes.push(node);
    return node;
  }

  chdir(path: string): string {
    const p = normalizePath(path, this.cwd), n = this.get(p);
    if (!n) throw new Error(`${path}: No such file or directory`);
    if (n.type !== 'directory') throw new Error(`${path}: Not a directory`);
    this.cwd = p;
    return this.cwd;
  }

  remove(path: string): void {
    const p = normalizePath(path, this.cwd), node = this.get(p);
    if (!node) throw new Error(`${p}: No such file or directory`);
    if (p === '/' || p === '/System' || p === '/Applications' || p === '/Users') throw new Error(`${p}: Operation not permitted`);
    if (node.readOnly || p.startsWith('/System/')) throw new Error(`${p}: Read-only file system`);
    const prefix = p + '/';
    this.nodes = this.nodes.filter(n => n.path !== p && !n.path.startsWith(prefix));
  }

  copy(source: string, destination: string): void {
    const src = normalizePath(source, this.cwd), dst = normalizePath(destination, this.cwd), node = this.get(src);
    if (!node) throw new Error(`${source}: No such file or directory`);
    const targetIsDir = this.get(dst)?.type === 'directory';
    const target = targetIsDir ? `${dst}/${basename(src)}` : dst;
    if (node.type === 'file') { this.writeFile(target, node.content); return; }
    this.mkdir(target);
    for (const child of this.list(src)) this.copy(child.path, `${target}/${basename(child.path)}`);
  }

  toJSON(): FSNode[] { return structuredClone(this.nodes); }
}
