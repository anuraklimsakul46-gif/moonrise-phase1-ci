import './style.css';
import type { SystemState } from './core/types';
import { advanceBackgroundMaintenance, createLocalSnapshot, findSnapshot, formatTimestamp, physicalSnapshotGB, referencedSnapshotGB } from './core/mfs';
import { VirtualFileSystem, basename } from './core/vfs';
import { PACKAGE_CATALOG, createCatalogPackage, installResolvedPackage, packageFilename, serializePackage, uninstallPackage } from './core/packages';
import { appendOperationIntents, SystemStore } from './core/persistence';
import { parseStateExport, serializeStateExport } from './core/stateTransfer';
import { NativeAdapter } from './core/nativeAdapter';
import { TerminalEngine } from './core/terminal';
import { esc, ico, icons, logoSVG, releaseText } from './ui/helpers';

type AppId = 'about' | 'terminal' | 'store' | 'files' | 'notes' | 'browser' | 'cleaner' | 'generic';
interface WinRecord { id: string; el: HTMLElement; app: AppId; kind?: string; payload?: unknown }
interface GenericPayload { title: string; body: string }

const desktop = document.createElement('div');
desktop.id = 'desktop';
desktop.innerHTML = `
<div class="wallpaper"><svg viewBox="0 0 1600 1000" preserveAspectRatio="xMidYMid slice"><defs><linearGradient id="sky" x1="0" y1="0" x2="0" y2="1"><stop stop-color="#132d38"/><stop offset=".55" stop-color="#35636b"/><stop offset="1" stop-color="#c18e68"/></linearGradient><radialGradient id="glow"><stop stop-color="#f2cf91" stop-opacity=".45"/><stop offset="1" stop-color="#f2cf91" stop-opacity="0"/></radialGradient></defs><rect width="1600" height="1000" fill="url(#sky)"/><circle cx="1160" cy="290" r="330" fill="url(#glow)"/><circle cx="1160" cy="290" r="105" fill="#f0d4a5"/><path d="M0 630 250 430 470 590 715 310 1000 620 1260 420 1600 610V1000H0Z" fill="#315e65" opacity=".7"/><path d="M0 765 290 560 530 715 800 480 1070 720 1340 540 1600 710V1000H0Z" fill="#1d3d46"/><path d="M0 880C330 800 560 920 850 845s510-30 750 30v125H0Z" fill="#142d35"/></svg></div>
<header class="menubar"><button class="mitem mbrand" data-menu="system">◉</button><button class="mitem" data-menu="file">File</button><button class="mitem" data-menu="edit">Edit</button><button class="mitem hide-small" data-menu="view">View</button><button class="mitem hide-small" data-menu="window">Window</button><button class="mitem hide-small" data-menu="help">Help</button><div class="mright"><button class="mitem" data-toast="Wi‑Fi|MR-Lab-5G · Connected">Wi‑Fi</button><button class="mitem" data-toast="Battery|96% · Power adapter">96%</button><button class="mitem" id="ccBtn">◉</button><button class="mitem" id="clock">Mon 28 Dec  19:24</button></div></header>
<div class="shortcuts" id="shortcuts"><button class="dicon" data-open="files"><svg viewBox="0 0 56 56"><path d="M5 14h18l5 6h23v28H5z" fill="#e3b567"/><path d="M5 21h46v27H5z" fill="#f1cb83"/></svg>Moonrise HD</button><button class="dicon" data-open="notes"><svg viewBox="0 0 56 56"><rect x="10" y="5" width="36" height="46" rx="5" fill="#f8f6ef"/><path d="M10 15h36" stroke="#d65b3c" stroke-width="5"/><path d="M16 25h23M16 32h20M16 39h22" stroke="#879395" stroke-width="2"/></svg>Release Notes</button></div>
<main id="windows"></main>
<div class="dockwrap"><nav class="dock">
<button class="dbtn" data-open="about" data-tip="About Moonrise"><svg viewBox="0 0 64 64"><rect x="3" y="3" width="58" height="58" rx="14" fill="#18262b"/><path d="M20 45V19h6v10l10-10h8L31 31l14 14h-8L26 34v11z" fill="#f2d6a5"/><circle cx="47" cy="17" r="4" fill="#d65b3c"/></svg></button>
<button class="dbtn" data-open="store" data-tip="App Store"><svg viewBox="0 0 64 64"><rect x="3" y="3" width="58" height="58" rx="14" fill="#2f7378"/><path d="M20 22h24l-2 27H22z" fill="none" stroke="white" stroke-width="3"/><path d="M25 22c0-9 14-9 14 0" fill="none" stroke="white" stroke-width="3"/></svg></button>
<button class="dbtn" data-open="browser" data-tip="Orbit Browser"><svg viewBox="0 0 64 64"><circle cx="32" cy="32" r="27" fill="#f2efe7"/><circle cx="32" cy="32" r="20" fill="#315f68"/><ellipse cx="32" cy="32" rx="10" ry="21" fill="none" stroke="#f2cf91" stroke-width="2"/><path d="M13 27h38M13 38h38" stroke="#f2cf91" stroke-width="2"/></svg></button>
<button class="dbtn" data-open="files" data-tip="Files"><svg viewBox="0 0 64 64"><path d="M5 15h22l6 7h26v35H5z" fill="#d19d54"/><path d="M5 25h54v32H5z" fill="#edc77f"/></svg></button>
<button class="dbtn" data-open="notes" data-tip="Text Editor"><svg viewBox="0 0 64 64"><rect x="9" y="4" width="46" height="56" rx="7" fill="#faf8f0"/><path d="M9 15h46" stroke="#d65b3c" stroke-width="7"/><path d="M17 28h30M17 36h25M17 44h29" stroke="#7d8a8b" stroke-width="3" stroke-linecap="round"/></svg></button>
<button class="dbtn" data-open="terminal" data-tip="Terminal"><svg viewBox="0 0 64 64"><rect x="3" y="7" width="58" height="50" rx="10" fill="#202c31"/><path d="M15 23l8 7-8 7M28 38h14" stroke="#91d1bd" stroke-width="3.5" fill="none" stroke-linecap="round"/></svg></button>
<button class="dbtn" data-open="cleaner" data-tip="系統管家"><svg viewBox="0 0 64 64"><rect x="3" y="3" width="58" height="58" rx="14" fill="#f5f2eb"/><path d="M22 40l22-22" stroke="#b77849" stroke-width="5" stroke-linecap="round"/><path d="M12 36l14 14M16 32l16 16" stroke="#d4a46c" stroke-width="4" stroke-linecap="round"/></svg></button>
</nav></div>`;
document.body.appendChild(desktop);

const store = await SystemStore.create();
const nativeAdapter = await NativeAdapter.detect();
if (nativeAdapter) await nativeAdapter.loadHostInfo();
const terminal = new TerminalEngine(store, nativeAdapter);
const windows = new Map<string, WinRecord>();
let z = 10, focused: WinRecord | undefined, storeCat = 'All', filePath = '/', cleanerView = 'overview', cleanerFreed = 0;
let termHistory: string[] = [], termIndex = 0;
const settingsSide = new Map<string, string>();

function refreshDynamic(): void {
  for (const w of windows.values()) {
    if (w.app === 'about') refreshSettings(w);
    if (w.app === 'store') renderStore(w.el.querySelector('#storeApps') as HTMLElement);
    if (w.app === 'cleaner') renderCleaner(w);
    if (w.app === 'files') renderFiles(w);
  }
  renderShortcuts();
}
store.subscribe(() => refreshDynamic());

function settingsSpecs(): string {
  const modeRow = `<div class="srow"><span>Runtime Mode</span><span>${nativeAdapter ? 'native-zfs（真 OpenZFS）' : 'web-simulated（瀏覽器模擬）'} <span class="pill">${nativeAdapter ? 'MFS Bridge' : 'Local'}</span></span></div>`;
  const mem = nativeAdapter && nativeAdapter.hostInfo.ramGB ? `${nativeAdapter.hostInfo.ramGB.toFixed(1)} GB (VM 實測)` : '32 GB';
  const osLine = nativeAdapter && nativeAdapter.hostInfo.release ? `FreeBSD ${nativeAdapter.hostInfo.release} · arm64` : '24.1.0 · release';
  return `<div class="about-top"><div class="kimi-logo">${logoSVG}</div><div><h1>Moonrise</h1><p>Version 1.0.2 (Build 24B61)</p><p class="byline">Designed and developed by Moonshot AI</p></div></div><div class="specs"><div class="srow"><span>Device</span><span>Moonrise Reference Station 14</span></div><div class="srow"><span>Chip</span><span>ARM64 (Apple Silicon / aarch64)</span></div><div class="srow"><span>Memory</span><span>${mem}</span></div><div class="srow"><span>Startup Disk</span><span>Moonrise HD (MFS)</span></div><div class="srow"><span>System</span><span>${osLine}</span></div><div class="srow"><span>Architecture</span><span>arm64</span></div>${modeRow}<div class="srow"><span>Kimi Services</span><span>${nativeAdapter ? 'Local daemon bridge' : 'Connected'} <span class="pill">Active</span></span></div><div class="srow"><span>Serial</span><span>MSR26CNK7Q48</span></div></div><button class="btn" data-action="update">Software Update…</button><button class="btn" data-open="notes">Release Notes</button>`;
}
function settingsStorage(mfs: SystemState['mfs']): string {
  const isNative = Boolean(nativeAdapter), pool = nativeAdapter?.poolInfo;
  const capLabel = pool && pool.sizeGB > 0 ? `${pool.sizeGB.toFixed(2)} GB（zpool 實測）` : (isNative ? 'zpool 實測載入中' : '1 TB');
  const jsonButtons = isNative ? `<button class="btn" data-action="compact-preview">預覽 Pending 回收（dry-run）</button>` : `<button class="btn" data-action="export-state-json">匯出狀態 JSON</button><button class="btn" data-action="import-state-json">匯入狀態 JSON</button>`;
  return `<h2>Storage</h2><p style="margin-top:-8px;color:${isNative ? '#2c6b52' : '#677073'};font-weight:${isNative ? '600' : '400'}">${isNative ? 'native-zfs · 真實 OpenZFS 後端（MFS daemon）' : 'web-simulated · 瀏覽器模擬'} · Dataset ${esc(mfs.container)}</p><div class="specs"><div class="srow"><span>Capacity</span><span>${capLabel}</span></div><div class="srow"><span>Available</span><span>${mfs.availableGB.toFixed(3)} GB</span></div><div class="srow"><span>Referenced by snapshots</span><span>${referencedSnapshotGB(mfs).toFixed(3)} GB</span></div><div class="srow"><span>Estimated physical</span><span>${isNative ? '以 zpool 實測 free／used 為準' : `${physicalSnapshotGB(mfs).toFixed(1)} GB (shared blocks counted once)`}</span></div></div>${mfs.snapshots.some(s=>s.cleanupAt) ? `<p style="font-size:11px;color:#7b623d">Scheduled maintenance: ${Math.max(0, Math.ceil(((mfs.snapshots.find(s=>s.cleanupAt)?.cleanupAt || Date.now()) - Date.now())/1000))} seconds remaining (runs automatically by supervised daemon service).</p>` : `<p style="font-size:11px;color:#47766c">Background snapshot maintenance is running / no due pending item shown.</p>`}<h3>Local Snapshots</h3><div class="snap-list"><div class="snap-head"><span>Name / Snapshot ID</span><span>Created</span><span>Size</span><span>Status</span></div>${mfs.snapshots.map(s => { const t = formatTimestamp(s.createdAt); return `<div class="snap-item" data-snapshot="${esc(s.id)}"><code>${esc(s.id)}</code><span>${esc(t.date)}<br>${esc(t.time)}</span><span>${s.referencedGB.toFixed(isNative ? 3 : 1)} GB</span><span class="state-tag ${s.status === 'Active' ? '' : 'warn'}">${esc(s.status)}</span></div>`; }).join('')}</div><p style="color:#677073;font-size:11px;line-height:1.5">${isNative ? '直接來自 /v1/mfs/status；HTTP compact 僅能 dry-run 預覽，實際到期回收由受監督的背景維護服務執行。' : 'Referenced size is an estimate. Physical usage is lower when snapshots share unchanged blocks.'}</p><button class="btn" data-open="terminal">Open Terminal</button><button class="btn" data-open="cleaner">系統管家</button><div style="margin-top:4px"><button class="btn" data-action="create-snapshot">＋ 建立快照</button>${jsonButtons}</div>`;
}
function settingsTransfer(mfs: SystemState['mfs'], fileCount: number, pkgCount: number, intentCount: number): string {
  if (nativeAdapter) {
    return `<h2>匯出／匯入狀態（JSON）— native-zfs 模式</h2><p style="font-size:13px;line-height:1.7;color:#3d4c50">目前桌面連接的是 <b>VM 內真實 OpenZFS（native-zfs）</b>。為避免把瀏覽器模擬資料混入真 ZFS，此模式下 JSON 狀態匯入／匯出已停用。</p><p style="font-size:12.5px;line-height:1.7;color:#4a5558">若要建立或排程清理真實快照，請使用 <b>Storage → ＋ 建立快照</b> 或終端機的 <code>mfs</code> 指令；若要玩 JSON 匯出／匯入與重放計畫，請開單機離線 HTML 或 GitHub Pages（<code>web-simulated</code> 模式），再用 <code>tools/import_state_plan.py</code> 產生安全 staging 匯入計畫。</p>`;
  }
  return `<h2>匯出／匯入狀態（JSON）</h2><p style="font-size:12.5px;line-height:1.65;color:#4a5558">把目前這個桌面裡的虛擬檔案、套件清單、快照與操作記錄存成一個 JSON 檔。下載到 Mac 後可永久保存，或拿到另一個瀏覽器匯入還原。</p><div class="specs"><div class="srow"><span>目前模式</span><span>web-simulated（瀏覽器模擬）</span></div><div class="srow"><span>虛擬檔案</span><span>${fileCount} 個節點（逐檔附 SHA-256）</span></div><div class="srow"><span>已裝套件</span><span>${pkgCount} 個（期望清單）</span></div><div class="srow"><span>快照</span><span>${mfs.snapshots.length} 個（內建 3 個種子快照重放時略過）</span></div><div class="srow"><span>操作意圖日誌</span><span>${intentCount} 筆</span></div></div><p style="font-size:12px;line-height:1.7;color:#4a5558;margin-top:14px"><b>未來同步回真 KimiOS（FreeBSD + mfs）時：</b><br>1. 虛擬路徑（包含 <code>/etc/passwd</code>、<code>/System/…</code>）只會寫進 MFS dataset 的 staging 目錄，<b>絕對不會覆蓋真系統檔</b>。<br>2. 套件格式已標明 <code>${'web-json-sha256-mrpackage'}</code>（<code>nativeCompatible: false</code>）。網頁的 .mrpkg 是 JSON＋SHA-256，跟原生 ZIP＋HMAC-SHA256 格式不同；真系統要安裝正式套件仍需原生 .mrpkg。<br>3. 快照的 GB 數字只是模擬參考值；未來真機重放用「操作意圖」，compact 也只先 dry-run。</p><div><button class="btn primary" data-action="export-state-json">匯出狀態 JSON（下載檔案）</button><button class="btn" data-action="copy-state-json">複製 JSON 到剪貼簿</button></div><div><button class="btn" data-action="import-state-json">匯入狀態 JSON…</button></div><p style="font-size:11px;color:#677073;line-height:1.6">小提醒：瀏覽器若把 JSON 開成新分頁，請改用「複製 JSON 到剪貼簿」後貼到文字編輯器存成 .json。所有資料只存在你自己的瀏覽器（IndexedDB），網頁不會把檔案上傳到 GitHub。</p>`;
}
function refreshSettings(w: WinRecord): void {
  const host = w.el.querySelector('#setContent') as HTMLElement | null; if (!host) return;
  const side = settingsSide.get(w.id) || 'general', mfs = store.state.mfs;
  if (side === 'storage') host.innerHTML = settingsStorage(mfs);
  else if (side === 'transfer') host.innerHTML = settingsTransfer(mfs, store.state.filesystem.length, store.state.installed.length, store.state.operationLog?.length ?? 0);
  else if (side === 'account') host.innerHTML = `<h2>Kimi Account</h2><p>Signed in as <b>holly@moonshot.example</b></p><div class="specs"><div class="srow"><span>Kimi ID</span><span>Connected</span></div><div class="srow"><span>System services</span><span>Sign-in, sync, software delivery</span></div></div>`;
  else if (side === 'update') host.innerHTML = `<h2>Software Update</h2><p>Moonrise 1.0.2 is the latest version.</p><p>Your system was last checked today at 18:38.</p><button class="btn" data-action="reset-demo">Reset Demo System State…</button>`;
  else host.innerHTML = settingsSpecs();
}

function windowHTML(title: string, body: string): string {
  return `<div class="titlebar"><div class="traffic"><button class="close" data-win="close" aria-label="Close">×</button><button class="mini" data-win="mini" aria-label="Minimize">−</button><button class="max" data-win="max" aria-label="Maximize">+</button></div><div class="wtitle">${esc(title)}</div></div>${body}`;
}
function openWindow(app: AppId, id: string = app, title?: string, body?: string): WinRecord {
  closeMenus();
  const existing = windows.get(id);
  if (existing) { existing.el.classList.remove('minimized'); focusWindow(existing); return existing; }
  const sizes: Record<AppId, [number, number]> = { about: [710, 535], terminal: [680, 390], store: [800, 540], files: [720, 470], notes: [720, 490], browser: [800, 535], cleaner: [990, 650], generic: [630, 450] };
  const positions: Record<AppId, [number, number]> = { about: [150, 66], terminal: [650, 425], store: [190, 58], files: [210, 88], notes: [245, 88], browser: [190, 65], cleaner: [145, 45], generic: [240, 100] };
  const [w, h] = sizes[app], [x, y] = positions[app];
  const el = document.createElement('section'); el.className = 'window focused'; el.dataset.app = app;
  el.style.cssText = `left:${Math.min(x, innerWidth - w - 15)}px;top:${y}px;width:${Math.min(w, innerWidth - 14)}px;height:${Math.min(h, innerHeight - 112)}px;z-index:${++z}`;
  const record: WinRecord = { id, el, app };
  if (title && body) el.innerHTML = windowHTML(title, body);
  if (app === 'about') el.innerHTML = windowHTML('About Moonrise', `<div class="body"><aside class="sidebar"><div class="sidehead">System</div><button class="sbtn active" data-side="general">${icons.general}General</button><button class="sbtn" data-side="account">${icons.account}Kimi Account</button><button class="sbtn" data-side="storage">${icons.storage}Storage</button><button class="sbtn" data-side="transfer">${icons.update}匯出／匯入 JSON</button><button class="sbtn" data-side="update">${icons.update}Software Update</button></aside><section class="main" id="setContent">${settingsSpecs()}</section></div>`);
  if (app === 'terminal') el.innerHTML = windowHTML('holly@moonrise — -zsh — 80×24', `<div class="terminal"><div class="termout">Last login: Mon Dec 28 18:47:09 on ttys001\nMoonrise shell 5.9.1 · Copyright © 2026 Moonshot AI\n</div><div class="tline"><span class="tprompt">holly@moonrise ~ %</span><input class="tinput" aria-label="Terminal command" autocomplete="off" spellcheck="false"></div></div>`);
  if (app === 'terminal' && nativeAdapter) (el.querySelector('.termout') as HTMLElement).textContent += `Connected to Moonrise native daemon (native-zfs). mfs talks to real OpenZFS; read-only system commands run as local non-root user via bridge.\n`;
  if (app === 'store') el.innerHTML = windowHTML('App Store — Moonshot AI', `<div class="store"><div class="storehead"><div class="brandline"><div class="mini-k">K</div><div><h2>Moonrise App Store</h2><p>Curated applications · Verified developer signatures</p></div><span class="onlinebadge" id="storeNet">Online · Package service ready</span></div><div class="cats">${['All', 'Productivity', 'Developer', 'Creativity', 'Utilities'].map(c => `<button class="cat ${c === storeCat ? 'active' : ''}" data-cat="${c}">${c}</button>`).join('')}</div><button class="btn" style="margin:0" data-action="import-package">Import Package…</button></div></div><div class="apps" id="storeApps"></div></div>`);
  if (app === 'files') el.innerHTML = windowHTML('Files', `<div class="body"><aside class="sidebar"><div class="sidehead">Locations</div>${[['/','Moonrise HD'],['/Applications','Applications'],['/Users/holly/Desktop','Desktop']].map(([p, n]) => `<button class="sbtn" data-file-path="${p}">${icons.folder}${n}</button>`).join('')}</aside><section class="files-main"><div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:8px"><span style="font-size:11px;color:#667">Virtual filesystem · changes persist</span><span><button class="btn" style="margin-top:0" data-action="new-folder">＋ Folder</button><button class="btn" style="margin-top:0" data-action="new-file">＋ Text File</button></span></div><div class="crumb" id="crumb"></div><div class="files" id="fileGrid"></div><div class="preview" id="filePreview"></div></section></div>`);
  if (app === 'notes') el.innerHTML = windowHTML('Release Notes — Text Editor', `<div class="body"><section class="editor"><div class="etools">Plain Text　<button data-action="saveNotes">Save</button></div><textarea aria-label="Release notes">${releaseText}</textarea></section></div>`);
  if (app === 'browser') el.innerHTML = windowHTML('Orbit Browser', `<div class="browser"><form class="bbar" id="browserForm"><button type="button" data-action="browserHome">⌂</button><input class="address" id="browserQuery" value="macOS" aria-label="Search"><button type="submit">Search</button></form><div class="bcontent" id="browserContent"><h2>Orbit Browser</h2><div class="netline">Private Relay · Network service ready</div></div></div>`);
  if (app === 'cleaner') el.innerHTML = windowHTML('系統管家 — Moonshot AI', `<div class="cleaner"><aside class="cleaner-side">${[['overview','▦　概覽'],['deep','✦　深度清理'],['files','◫　智能檔案清理'],['analysis','◔　硬碟空間分析'],['privacy','◌　隱私清理'],['uninstall','▣　卸載安裝應用程式'],['updates','↻　應用程式更新'],['startup','◷　啟動項目管理'],['optimize','⌁　系統最佳化'],['maintain','⚙　系統維護']].map(([v, n]) => `<button class="sbtn ${cleanerView === v ? 'active' : ''}" data-clean-view="${v}">${n}</button>`).join('')}</aside><section class="cleaner-main" id="cleanerMain"></section></div>`);
  document.getElementById('windows')!.appendChild(el);
  windows.set(id, record); focusWindow(record); wireWindow(record); refreshDynamic();
  if (app === 'terminal') { const input = el.querySelector('.tinput') as HTMLInputElement; input.focus(); input.addEventListener('keydown', e => onTerminalKey(e, el)); el.querySelector('.terminal')!.addEventListener('click', () => input.focus()); }
  if (app === 'browser') { (el.querySelector('#browserForm') as HTMLFormElement).onsubmit = e => { e.preventDefault(); void searchWeb((el.querySelector('#browserQuery') as HTMLInputElement).value); }; void searchWeb('macOS'); }
  return record;
}
function openGeneric(title: string, html: string): WinRecord {
  return openWindow('generic', `generic-${title}`, title, `<div class="body"><div class="docview">${html}</div></div>`);
}
function focusWindow(w: WinRecord): void { windows.forEach(x => x.el.classList.remove('focused')); w.el.classList.add('focused'); w.el.style.zIndex = String(++z); focused = w; }
function wireWindow(w: WinRecord): void {
  const el = w.el;
  el.addEventListener('pointerdown', () => focusWindow(w));
  el.querySelector('[data-win="close"]')!.addEventListener('click', () => { windows.delete(w.id); el.remove(); });
  el.querySelector('[data-win="mini"]')!.addEventListener('click', () => el.classList.add('minimized'));
  el.querySelector('[data-win="max"]')!.addEventListener('click', () => {
    if (el.classList.contains('max')) { el.classList.remove('max'); el.style.left = el.dataset.restoreleft || ''; el.style.top = el.dataset.restoretop || ''; el.style.width = el.dataset.restorewidth || ''; el.style.height = el.dataset.restoreheight || ''; }
    else { el.dataset.restoreleft = el.style.left; el.dataset.restoretop = el.style.top; el.dataset.restorewidth = el.style.width; el.dataset.restoreheight = el.style.height; el.style.left = '0'; el.style.top = '29px'; el.style.width = '100vw'; el.style.height = 'calc(100dvh - 29px)'; el.classList.add('max'); }
  });
  const bar = el.querySelector('.titlebar') as HTMLElement;
  bar.addEventListener('pointerdown', e => {
    if ((e.target as HTMLElement).closest('button')) return;
    const sx = e.clientX, sy = e.clientY, r = el.getBoundingClientRect(), ox = r.left, oy = r.top;
    const move = (ev: PointerEvent) => { el.style.left = Math.max(-r.width + 100, Math.min(innerWidth - 100, ox + ev.clientX - sx)) + 'px'; el.style.top = Math.max(29, Math.min(innerHeight - 100, oy + ev.clientY - sy)) + 'px'; };
    const up = () => { removeEventListener('pointermove', move); removeEventListener('pointerup', up); };
    addEventListener('pointermove', move); addEventListener('pointerup', up);
  });
}

function renderStore(host: HTMLElement | null): void {
  if (!host) return;
  const list = PACKAGE_CATALOG.filter(a => storeCat === 'All' || a.category === storeCat);
  host.innerHTML = list.map(a => {
    const isInstalled = store.state.installed.some(p => p.manifest.id === a.id);
    const deps = Object.keys(a.dependencies || {});
    return `<div class="appitem"><div class="appicon" style="background:${a.color}">${a.name[0]}</div><div class="appinfo"><b>${esc(a.name)}</b><p>${esc(a.description)}</p><small>${a.version} · ${a.sizeMB} MB · ${esc(a.publisher)}${deps.length ? ` · Requires ${deps.join(', ')}` : ''}</small></div><div>${isInstalled ? `<div style="display:flex;gap:4px;white-space:nowrap"><button class="dlbtn" data-open-package="${a.id}">Open</button><button class="dlbtn" data-remove-package="${a.id}">×</button></div>` : `<button class="dlbtn" data-install="${a.id}">GET</button>`}<div class="progress" id="prog-${a.id}" style="display:none"><i></i></div></div></div>`;
  }).join('');
}
async function downloadCatalogPackage(id: string): Promise<void> {
  const pkg = await createCatalogPackage(id), blob = serializePackage(pkg), url = URL.createObjectURL(blob), link = document.createElement('a');
  link.href = url; link.download = packageFilename(pkg); document.body.appendChild(link); link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(url), 2000);
}
async function installFromStore(id: string, button: HTMLButtonElement): Promise<void> {
  button.disabled = true; button.textContent = '…';
  const bar = document.querySelector(`#prog-${id}`) as HTMLElement, fill = bar?.querySelector('i') as HTMLElement;
  if (bar) bar.style.display = 'block';
  try {
    for (const p of [25, 50, 75]) { await new Promise(r => setTimeout(r, 80)); if (fill) fill.style.width = p + '%'; }
    const nextVFS = new VirtualFileSystem(store.state.filesystem, store.state.cwd);
    const installed = await installResolvedPackage(id, createCatalogPackage, nextVFS, store.state.installed);
    const added = installed.filter(p => !store.state.installed.some(old => old.manifest.id === p.manifest.id));
    store.update(state => { state.filesystem = nextVFS.toJSON(); state.installed = installed; appendOperationIntents(state, added.map(p => ({ type: 'package.install' as const, at: Date.now(), packageId: p.manifest.id, name: p.manifest.name, version: p.manifest.version }))); });
    await downloadCatalogPackage(id);
    if (fill) fill.style.width = '100%';
    const root = PACKAGE_CATALOG.find(p => p.id === id), deps = root?.dependencies ? Object.keys(root.dependencies) : [];
    toast('App Store', `${root?.name} was verified and installed${deps.length ? ` with dependencies: ${deps.join(', ')}` : ''}.`);
  } catch (error) { toast('Installation failed', (error as Error).message); button.disabled = false; button.textContent = 'Retry'; }
}
const packageFileInput = document.createElement('input');
packageFileInput.type = 'file'; packageFileInput.accept = '.mrpkg,application/json'; packageFileInput.style.display = 'none'; document.body.appendChild(packageFileInput);
packageFileInput.addEventListener('change', async () => {
  const file = packageFileInput.files?.[0]; packageFileInput.value = ''; if (!file) return;
  try {
    const pkg = JSON.parse(await file.text());
    const nextVFS = new VirtualFileSystem(store.state.filesystem, store.state.cwd);
    const installed = await installResolvedPackage(pkg.manifest.id, async id => id === pkg.manifest.id ? pkg : createCatalogPackage(id), nextVFS, store.state.installed);
    const added = installed.filter(p => !store.state.installed.some(old => old.manifest.id === p.manifest.id));
    store.update(state => { state.filesystem = nextVFS.toJSON(); state.installed = installed; appendOperationIntents(state, added.map(p => ({ type: 'package.install' as const, at: Date.now(), packageId: p.manifest.id, name: p.manifest.name, version: p.manifest.version }))); });
    toast('App Store', `${pkg.manifest.name} ${pkg.manifest.version} imported and installed after verification.`);
  } catch (error) { toast('Import rejected', (error as Error).message); }
});
function renderShortcuts(): void {
  const host = document.getElementById('shortcuts')!, ids = new Set(store.state.installed.map(p => p.manifest.id));
  host.querySelectorAll('.package-shortcut').forEach(el => { const id = (el as HTMLElement).dataset.openPackage || ''; if (!ids.has(id)) el.remove(); });
  for (const item of store.state.installed) {
    if (document.getElementById(`desk-${item.manifest.id}`)) continue;
    const b = document.createElement('button'); b.className = 'dicon package-shortcut'; b.id = `desk-${item.manifest.id}`;
    b.dataset.openPackage = item.manifest.id;
    b.innerHTML = `<svg viewBox="0 0 56 56"><rect x="6" y="6" width="44" height="44" rx="11" fill="${item.manifest.color}"/><text x="28" y="36" text-anchor="middle" fill="white" font-size="23" font-family="sans-serif">${item.manifest.name[0]}</text></svg>${esc(item.manifest.name.split(' ')[0])}`;
    host.appendChild(b);
  }
}
function openPackage(id: string): void {
  const item = store.state.installed.find(p => p.manifest.id === id); if (!item) return;
  openGeneric(item.manifest.name, `<h2>${esc(item.manifest.name)}</h2><p>${esc(item.manifest.description)}</p><div class="specs"><div class="srow"><span>Version</span><span>${item.manifest.version}</span></div><div class="srow"><span>Developer</span><span>${esc(item.manifest.publisher)}</span></div><div class="srow"><span>Location</span><span>${esc(item.installPath)}</span></div><div class="srow"><span>Status</span><span>Installed and integrity-verified</span></div></div><button class="btn" data-action="verify-package" data-package="${item.manifest.id}">Verify Package</button><button class="btn" data-remove-package="${item.manifest.id}">Remove Package…</button>`);
}

function renderFiles(w: WinRecord): void {
  const vfs = new VirtualFileSystem(store.state.filesystem, store.state.cwd), host = w.el.querySelector('#fileGrid') as HTMLElement, crumb = w.el.querySelector('#crumb') as HTMLElement, preview = w.el.querySelector('#filePreview') as HTMLElement;
  if (!vfs.get(filePath)) filePath = '/';
  crumb.textContent = filePath === '/' ? `Moonrise HD · ${store.state.mfs.availableGB.toFixed(1)} GB available` : filePath;
  try {
    const nodes = vfs.list(filePath);
    host.innerHTML = nodes.map(n => `<button class="fileitem fitem" data-vfs-path="${esc(n.path)}" data-vfs-type="${n.type}"><svg viewBox="0 0 50 50"><path d="M4 12h16l4 5h22v25H4z" fill="${n.type === 'directory' ? '#e7ba6d' : '#a6bfc0'}"/><rect x="8" y="21" width="34" height="17" rx="2" fill="#f4cc83"/></svg><div>${esc(basename(n.path))}</div></button>`).join('');
    preview.innerHTML = `<span>${nodes.length} items · Select a folder to open, or a file to edit.</span>`;
  } catch (e) { preview.textContent = (e as Error).message; }
}
function renderCleaner(w: WinRecord): void {
  const host = w.el.querySelector('#cleanerMain') as HTMLElement | null; if (!host) return;
  const mfs = store.state.mfs;
  if (nativeAdapter && cleanerView === 'overview') {
    const pending = mfs.snapshots.filter(s => s.status === 'Pending Cleanup');
    const purgeable = pending.reduce((sum, s) => sum + s.uniqueGB, 0);
    const poolGB = nativeAdapter.poolInfo?.sizeGB || 0;
    host.innerHTML = `<div class="cleaner-title">概覽 · native-zfs（真 OpenZFS）</div><div class="cards2"><div class="ccard"><div class="ctitle">MFS 快照即時狀態</div><div class="metric4"><div class="metric"><label>快照總數</label><strong>${mfs.snapshots.length}</strong></div><div class="metric"><label>Pending</label><strong class="amber">${pending.length}</strong></div><div class="metric"><label>Pool 可用 GB</label><strong>${mfs.availableGB.toFixed(2)}</strong></div><div class="metric"><label>Unique 估計 GB</label><strong>${purgeable.toFixed(3)}</strong></div></div><div class="netstats"><span>資料來源</span><span>http://127.0.0.1:8765/v1/mfs/status（每 3 秒同步）</span></div></div><div class="ccard"><div class="ctitle">裝置資訊</div><div class="specs"><div class="srow"><span>系統</span><span>FreeBSD ${esc(nativeAdapter.hostInfo.release || '')} · ARM64</span></div><div class="srow"><span>記憶體</span><span>${nativeAdapter.hostInfo.ramGB ? nativeAdapter.hostInfo.ramGB.toFixed(2) + ' GB（實測）' : 'VM'}</span></div><div class="srow"><span>Dataset</span><span>${esc(mfs.container)}</span></div></div></div><div class="ccard"><div class="ctitle">空間清理</div><div style="font-size:12px;line-height:1.6">系統管家不會繞過快照政策刪除快照。下方按鈕只呼叫 daemon 做 <b>dry-run 預覽</b>，實際到期回收由受監督背景服務處理。</div><button class="btn primary" data-action="compact-preview">預覽 Pending 回收（dry-run）</button></div><div class="ccard"><div class="ctitle">磁碟空間　◉ Moonrise HD</div><div class="freebig">${mfs.availableGB.toFixed(3)} GB</div><div style="font-size:11.5px;color:#677073">${poolGB ? `zpool 總容量約 ${poolGB.toFixed(2)} GB` : 'zpool 實測空間'}</div><div class="diskbar"><i style="width:${poolGB ? Math.min(99, Math.max(0, (poolGB - mfs.availableGB) / poolGB * 100)) : 20}%"></i></div></div></div>`;
    return;
  }
  if (cleanerView === 'overview') {
    host.innerHTML = `<div class="cleaner-title">概覽</div><div class="cards2"><div class="ccard"><div class="ctitle">裝置狀態</div><div class="metric4"><div class="metric"><label>▣ CPU</label><strong>56%</strong><div class="bar"><i style="width:56%"></i></div></div><div class="metric"><label>▤ 記憶體</label><strong class="amber">83%</strong><div class="bar"><i style="width:83%;background:#a9571c"></i></div></div><div class="metric"><label>▣ GPU</label><strong>20%</strong><div class="bar"><i style="width:20%"></i></div></div><div class="metric"><label>♨ CPU 溫度</label><strong>57°C</strong><div class="bar"><i style="width:57%"></i></div></div></div><div class="netstats"><span>◇ Wi‑Fi<br>◈ 磁碟</span><span>上傳　9.30 KB/s<br>讀取　104 MB/s</span><span>下載　19.6 KB/s<br>寫入　1.69 MB/s</span></div></div><div class="ccard"><div class="ctitle">裝置資訊</div><div class="specs"><div class="srow"><span>名稱</span><span>Holly的Moonrise Station</span></div><div class="srow"><span>處理器</span><span>MC2 · 10 核心 · 10 執行緒</span></div><div class="srow"><span>記憶體</span><span>32.00 GB</span></div><div class="srow"><span>系統</span><span>Moonrise 1.0.2 · ARM64</span></div></div></div><div class="ccard"><div class="ctitle">空間清理</div><div class="freebox">605.77 MB</div><div style="font-size:11px;color:#677073">Moonrise HD · 本機掃描結果</div><div class="cleanlink"><button data-clean-view="deep">查看並清理　›</button></div></div><div class="ccard"><div class="ctitle">磁碟空間　◉ Moonrise HD</div><div class="freebig">${mfs.availableGB.toFixed(2)} GB</div><div style="font-size:11.5px;color:#677073">總容量 994.14 GB · 快照狀態即時同步</div><div class="diskbar"><i style="width:${Math.min(99, (994.14 - mfs.availableGB) / 994.14 * 100)}%"></i></div><p style="font-size:11px;color:#666">Local snapshots: ${mfs.snapshots.length} · Unique reclaimable: ${mfs.snapshots.filter(s => s.status === 'Pending Cleanup').reduce((sum, s) => sum + s.uniqueGB, 0).toFixed(1)} GB</p></div></div>`;
  } else if (cleanerView === 'deep' && nativeAdapter) {
    host.innerHTML = `<div class="cleaner-title">深度清理（native-zfs 安全政策）</div><div class="ccard clean-list"><p style="font-size:12.5px;line-height:1.7">HTTP bridge 已停用破壞性 compact（<code>apply=false</code> 強制 dry-run）。請按下方按鈕預覽到期 Pending 快照；真正到期清理會由背景維護服務自動完成。Pinned 與 Active 快照永不受影響。</p><button class="btn primary" data-action="compact-preview">預覽可回收項目（不刪除）</button></div>`;
  } else if (cleanerView === 'deep') {
    host.innerHTML = `<div class="cleaner-title">深度清理</div><div class="ccard clean-list"><div class="srow"><span>✓</span><span>系統更新暫存與快取（不包含快照）</span><span>1.94 GB</span></div><p style="color:#6c7375;font-size:11px">MFS 快照由系統快照服務管理，系統管家不會刪除它們。</p><button class="btn primary" data-action="cleaner-clean">${cleanerFreed ? '再次檢查' : '清理一般快取 1.94 GB'}</button></div>`;
  } else host.innerHTML = `<div class="cleaner-title">${esc(w.el.querySelector(`.cleaner-side [data-clean-view="${cleanerView}"]`)?.textContent?.trim() || '系統工具')}</div><div class="ccard"><p>此模組使用目前系統狀態運作。Pending Cleanup 與普通應用程式快取是兩套不同的清理流程。</p></div>`;
}

async function searchWeb(q: string): Promise<void> {
  const box = document.getElementById('browserContent'); if (!box) return;
  box.innerHTML = `<h2>Searching “${esc(q)}”…</h2>`;
  try {
    const r = await fetch('https://zh.wikipedia.org/w/api.php?action=query&list=search&srsearch=' + encodeURIComponent(q) + '&utf8=1&format=json&origin=*');
    if (!r.ok) throw new Error('Network error'); const data = await r.json(), results = data.query.search as Array<{ title: string; snippet: string }>;
    box.innerHTML = `<h2>${esc(q)}</h2><div class="netline">Live results from Wikipedia · ${results.length} results returned</div>` + results.map(x => `<div class="searchres"><a href="https://zh.wikipedia.org/wiki/${encodeURIComponent(x.title.replaceAll(' ', '_'))}" target="_blank" rel="noopener">${esc(x.title)}</a><p>${x.snippet}</p></div>`).join('');
  } catch { box.innerHTML = `<h2>Network unavailable</h2><p>Orbit could not reach the live search service.</p>`; }
}

async function onTerminalKey(e: KeyboardEvent, windowEl: HTMLElement): Promise<void> {
  const input = e.target as HTMLInputElement, out = windowEl.querySelector('.termout') as HTMLElement;
  if (e.key === 'ArrowUp') { e.preventDefault(); if (termIndex > 0) input.value = termHistory[--termIndex] || ''; return; }
  if (e.key === 'ArrowDown') { e.preventDefault(); if (termIndex < termHistory.length) input.value = termHistory[++termIndex] || ''; return; }
  if (e.key !== 'Enter' || input.dataset.busy === '1') return;
  const raw = input.value.trim();
  if (raw === 'clear') { out.textContent = ''; input.value = ''; return; }
  input.dataset.busy = '1'; input.disabled = true;
  try {
    const result = await terminal.executeAsync(raw);
    termHistory.push(raw); termIndex = termHistory.length;
    out.innerHTML += `<div><span class="tprompt">holly@moonrise ~ %</span> ${esc(raw)}</div>${result.stdout ? `<div>${esc(result.stdout).replace(/\n/g, '<br>')}</div>` : ''}${result.stderr ? `<div class="term-stderr">${esc(result.stderr).replace(/\n/g, '<br>')}</div>` : ''}${result.exitCode !== 0 ? `<div class="ansi-muted" style="color:#91a3a4">[exit ${result.exitCode}]</div>` : ''}`;
    out.parentElement!.scrollTop = out.parentElement!.scrollHeight; input.value = '';
  } finally { delete input.dataset.busy; input.disabled = false; input.focus(); }
}

let stateFileInput: HTMLInputElement | null = null;
function createStateFileInput(): HTMLInputElement {
  const input = document.createElement('input');
  input.type = 'file'; input.accept = '.json,application/json'; input.style.display = 'none';
  input.addEventListener('change', async () => {
    const file = input.files?.[0]; input.value = '';
    if (!file) return;
    if (file.size > 32 * 1024 * 1024) { toast('匯入失敗', 'JSON 檔案超過 32 MB 上限。'); return; }
    await importStateJsonText(await file.text());
  });
  document.body.appendChild(input);
  return input;
}
function downloadJsonText(filename: string, text: string): void {
  const blob = new Blob([text], { type: 'application/json' }), url = URL.createObjectURL(blob), link = document.createElement('a');
  link.href = url; link.download = filename; document.body.appendChild(link); link.click(); link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 5000);
}
function stateExportFilename(): string {
  const d = new Date(), pad = (n: number): string => String(n).padStart(2, '0');
  return `moonrise-state-export-${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}-${pad(d.getHours())}${pad(d.getMinutes())}${pad(d.getSeconds())}.json`;
}
async function exportStateJsonDownload(): Promise<string> {
  const text = await serializeStateExport(store.state), filename = stateExportFilename();
  downloadJsonText(filename, text);
  toast('狀態已匯出', `已產生 ${filename}（${(text.length / 1024).toFixed(1)} KB）。若瀏覽器開成新分頁，請改用複製 JSON。`);
  return text;
}
async function importStateJsonText(text: string, confirmFn: (message: string) => boolean = message => window.confirm(message)): Promise<boolean> {
  if (nativeAdapter) { toast('native-zfs 模式', 'VM 快照由真 OpenZFS 管理，已停用模擬 JSON 匯入以避免混用兩種模式。'); return false; }
  try {
    const parsed = await parseStateExport(text), s = parsed.summary;
    const accepted = confirmFn(`確認匯入這份 Moonrise 狀態嗎？\n\n來源：${s.productLabel}（${s.mode}）\n匯出時間：${s.exportedAt}\n檔案：${s.fileCount} 個（另有 ${s.directoryCount} 個目錄）\n套件：${s.packageCount} 個\n快照：${s.snapshotCount} 個\n操作意圖記錄：${s.intentCount} 筆\n\n按「確定」後會取代目前瀏覽器裡的模擬狀態並寫入 IndexedDB。`);
    if (!accepted) return false;
    store.replace(parsed.state);
    await store.flush();
    toast('狀態匯入完成', `已載入 ${s.fileCount} 個檔案、${s.packageCount} 個套件與 ${s.snapshotCount} 個快照。`);
    return true;
  } catch (error) { toast('匯入失敗', (error as Error).message); return false; }
}

function toast(title: string, message: string): void {
  let el = document.querySelector('.toast') as HTMLElement | null;
  if (!el) { el = document.createElement('div'); el.className = 'toast'; document.body.appendChild(el); }
  el.innerHTML = `<b>${esc(title)}</b><div>${esc(message)}</div>`; el.classList.add('show'); clearTimeout((window as unknown as Record<string, number>).__toastTimer);
  (window as unknown as Record<string, number>).__toastTimer = window.setTimeout(() => el.classList.remove('show'), 3500);
  el.onclick = () => el.classList.remove('show');
}
function closeMenus(): void { document.querySelectorAll('.popup,.cc').forEach(e => e.remove()); document.querySelectorAll('.mitem.active').forEach(e => e.classList.remove('active')); }

document.addEventListener('click', async e => {
  const target = e.target as HTMLElement;
  const opener = target.closest('[data-open]') as HTMLElement | null;
  if (opener) { const app = opener.dataset.open as AppId; if (app) openWindow(app); closeMenus(); return; }
  const menu = target.closest('[data-menu]') as HTMLElement | null;
  if (menu) { openMenu(menu.dataset.menu || 'system', menu); return; }
  const side = target.closest('[data-side]') as HTMLElement | null;
  if (side) { const w = [...windows.values()].find(x => x.el.contains(side))!; settingsSide.set(w.id, side.dataset.side || 'general'); w.el.querySelectorAll('[data-side]').forEach(x => x.classList.toggle('active', x === side)); w.el.querySelector('.wtitle')!.textContent = 'System Settings'; refreshSettings(w); return; }
  const cat = target.closest('[data-cat]') as HTMLElement | null;
  if (cat) { storeCat = cat.dataset.cat || 'All'; const w = [...windows.values()].find(x => x.el.contains(cat))!; w.el.querySelectorAll('.cat').forEach(x => x.classList.toggle('active', x === cat)); renderStore(w.el.querySelector('#storeApps')); return; }
  const install = target.closest('[data-install]') as HTMLButtonElement | null;
  if (install) { await installFromStore(install.dataset.install || '', install); return; }
  const removePkg = target.closest('[data-remove-package]') as HTMLElement | null;
  if (removePkg) { const id = removePkg.dataset.removePackage || '', item = store.state.installed.find(p => p.manifest.id === id); if (item && confirm(`Remove ${item.manifest.name} from Moonrise?`)) { try { const vfs = new VirtualFileSystem(store.state.filesystem, store.state.cwd), installed = uninstallPackage(id, vfs, store.state.installed); store.update(s => { s.filesystem = vfs.toJSON(); s.installed = installed; appendOperationIntents(s, [{ type: 'package.remove', at: Date.now(), packageId: id }]); }); toast('Package Removed', `${item.manifest.name} was removed.`); } catch (err) { toast('Removal blocked', (err as Error).message); } } return; }
  const openPkg = target.closest('[data-open-package]') as HTMLElement | null;
  if (openPkg) { openPackage(openPkg.dataset.openPackage || ''); return; }
  const cleanView = target.closest('[data-clean-view]') as HTMLElement | null;
  if (cleanView) { const w = [...windows.values()].find(x => x.el.contains(cleanView))!; cleanerView = cleanView.dataset.cleanView || 'overview'; w.el.querySelectorAll<HTMLElement>('.cleaner-side .sbtn').forEach(x => x.classList.toggle('active', x.dataset.cleanView === cleanerView)); renderCleaner(w); return; }
  const fp = target.closest('[data-file-path]') as HTMLElement | null;
  if (fp) { filePath = fp.dataset.filePath || '/'; const w = [...windows.values()].find(x => x.el.contains(fp))!; renderFiles(w); return; }
  const item = target.closest('[data-vfs-path]') as HTMLElement | null;
  if (item) { const w = [...windows.values()].find(x => x.el.contains(item))!; const p = item.dataset.vfsPath || '/', preview = w.el.querySelector('#filePreview') as HTMLElement; if (item.dataset.vfsType === 'directory') { filePath = p; renderFiles(w); } else { const vfs = new VirtualFileSystem(store.state.filesystem); preview.innerHTML = `<div style="margin-bottom:6px;font-weight:600">${esc(p)}</div><textarea id="vfsEditor" style="width:100%;height:150px;font:12px/1.5 monospace">${esc(vfs.readFile(p))}</textarea><button class="btn" data-save-vfs="${esc(p)}">Save File</button>`; } return; }
  const toastEl = target.closest('[data-toast]') as HTMLElement | null;
  if (toastEl) { const [t, m] = (toastEl.dataset.toast || '').split('|'); toast(t, m); return; }
  const actionEl = target.closest('[data-action]') as HTMLElement | null;
  if (actionEl) {
    const action = actionEl.dataset.action;
    if (action === 'update') toast('Software Update', 'Moonrise 1.0.2 is up to date.');
    if (action === 'saveNotes') { try { const area = actionEl.closest('.editor')?.querySelector('textarea'); const vfs = new VirtualFileSystem(store.state.filesystem); vfs.writeFile('/Users/holly/Desktop/Release Notes.txt', area?.value || ''); store.update(s => { s.filesystem = vfs.toJSON(); }); toast('Text Editor', 'Saved to Desktop/Release Notes.txt'); } catch (err) { toast('Save failed', (err as Error).message); } }
    if (action === 'browserHome') { void searchWeb('operating system'); }
    if (action === 'cleaner-clean') {
      if (nativeAdapter) {
        try { const res = await nativeAdapter.compactPreview(); toast('系統管家（dry-run）', `預覽：${res.count} 個到期項目、約 ${res.reclaimed_gb.toFixed(3)} GB；未透過 HTTP 刪除任何快照。`); }
        catch (err) { toast('預覽失敗', (err as Error).message); }
      } else { cleanerFreed += 1.94; actionEl.textContent = '一般快取清理完成 · 快照未變'; toast('系統管家', '已清理 1.94 GB 一般快取；MFS 快照由快照服務另行管理。'); }
    }
    if (action === 'reset-demo' && confirm('Reset virtual packages, files and snapshot state to initial defaults?')) { localStorage.clear(); indexedDB.deleteDatabase('moonrise-os'); toast('System Reset', 'Reset scheduled. The desktop will reload.'); setTimeout(() => location.reload(), 600); }
    if (action === 'import-package') packageFileInput.click();
    if (action === 'export-state-json') { if (nativeAdapter) toast('native-zfs 模式', '真 ZFS 快照由 mfs 原生管理，JSON 模擬匯出已停用。'); else await exportStateJsonDownload(); }
    if (action === 'compact-preview') {
      if (!nativeAdapter) toast('web-simulated 模式', '此預覽按鈕僅在 native-zfs 模式連接真 daemon。');
      else {
        try {
          const res = await nativeAdapter.compactPreview();
          toast('Compact dry-run（未刪除）', `到期 Pending：${res.count} 個，估計可回收 ${res.reclaimed_gb.toFixed(3)} GB。實際回收由背景服務執行。`);
          const mfs = await nativeAdapter.refreshMfs(store.state.mfs);
          store.update(s => { s.mfs = mfs; });
        } catch (err) { toast('預覽失敗', (err as Error).message); }
      }
    }
    if (action === 'copy-state-json') {
      try {
        const text = await serializeStateExport(store.state);
        await navigator.clipboard.writeText(text);
        toast('已複製 JSON', `已複製 ${(text.length / 1024).toFixed(1)} KB 狀態 JSON 到剪貼簿。`);
      } catch { await exportStateJsonDownload(); toast('剪貼簿不可用', '瀏覽器不允許直接寫入剪貼簿，已改為下載 JSON 檔。'); }
    }
    if (action === 'import-state-json') {
      if (!stateFileInput) stateFileInput = createStateFileInput();
      stateFileInput.click();
    }
    if (action === 'create-snapshot') {
      const label = prompt(nativeAdapter ? '真實 ZFS 快照名稱（在 zroot/moonrise 上建立）：' : '快照名稱（未來會以操作意圖重放到真 mfs）：', `Manual Snapshot ${new Date().toLocaleTimeString('zh-TW', { hour12: false })}`);
      if (label !== null && nativeAdapter) {
        const pin = confirm('要設為 Pinned（鎖定、不被自動清理）嗎？\n「確定」＝Pinned；「取消」＝一般 Active 快照。');
        try {
          const created = await nativeAdapter.createSnapshot({ label, pinned: pin });
          const mfs = await nativeAdapter.refreshMfs(store.state.mfs);
          store.update(s => { s.mfs = mfs; });
          toast('真實快照已建立', `${created.zfs_name}（${created.status}，native-zfs）`);
        } catch (err) { toast('建立真實快照失敗', (err as Error).message); }
      } else if (label !== null) {
        const pin = confirm('要設為 Pinned（鎖定、不被自動清理）嗎？\n「確定」＝Pinned；「取消」＝一般 Active 快照。');
        try {
          const now = Date.now();
          store.update(s => {
            const { state, snapshot } = createLocalSnapshot(s.mfs, label, 'manual', now, pin ? { pinned: true } : {});
            s.mfs = state;
            appendOperationIntents(s, [{ type: 'snapshot.create', at: now, label: snapshot.label, kind: 'manual', localSnapshotId: snapshot.id, ...(pin ? { pinned: true } : {}) }]);
          });
          toast('快照已建立', `已建立 ${pin ? 'Pinned' : 'Active'} 快照（web-simulated）。`);
        } catch (err) { toast('建立快照失敗', (err as Error).message); }
      }
    }
    if (action === 'new-folder' || action === 'new-file') { const name = prompt(action === 'new-folder' ? 'New folder name:' : 'New text file name:', action === 'new-folder' ? 'Untitled Folder' : 'note.txt'); if (name && !name.includes('/')) { try { const vfs = new VirtualFileSystem(store.state.filesystem, store.state.cwd); if (action === 'new-folder') vfs.mkdir(`${filePath}/${name}`); else vfs.writeFile(`${filePath}/${name}`, ''); store.update(s => { s.filesystem = vfs.toJSON(); }); } catch (err) { toast('File operation failed', (err as Error).message); } } }
    if (action === 'verify-package') toast('Package Verification', `Verified SHA-256 integrity for ${actionEl.dataset.package}.`);
  }
  const saveVfs = target.closest('[data-save-vfs]') as HTMLElement | null;
  if (saveVfs) { const p = saveVfs.dataset.saveVfs || '', editor = document.getElementById('vfsEditor') as HTMLTextAreaElement; try { const vfs = new VirtualFileSystem(store.state.filesystem); vfs.writeFile(p, editor.value); store.update(s => { s.filesystem = vfs.toJSON(); }); toast('Files', 'File saved to virtual disk.'); } catch (err) { toast('Save failed', (err as Error).message); } }
  if (!target.closest('.popup') && !target.closest('.cc') && target.id !== 'ccBtn') closeMenus();
});

document.getElementById('ccBtn')!.addEventListener('click', () => {
  closeMenus(); const c = document.createElement('div'); c.className = 'cc';
  c.innerHTML = `<div class="cc-grid"><button class="cc-tile on"><b>Wi‑Fi</b>MR-Lab-5G</button><button class="cc-tile on"><b>Kimi Services</b>Connected</button></div><div class="cc-row">Background snapshot maintenance is managed by the MFS service. Open Storage to view live state.</div>`;
  document.body.appendChild(c);
});
function openMenu(type: string, button: HTMLElement): void {
  closeMenus(); button.classList.add('active');
  const map: Record<string, Array<[string, () => void]>> = {
    system: [['About Moonrise', () => openWindow('about')], ['App Store…', () => openWindow('store')], ['Software Update…', () => toast('Software Update', 'Moonrise 1.0.2 is up to date.')], ['Full Screen', () => { void document.documentElement.requestFullscreen?.(); }]],
    file: [['New Terminal', () => openWindow('terminal')], ['Open Files', () => openWindow('files')]],
    edit: [['Release Notes', () => openWindow('notes')]], view: [['Full Screen', () => { void document.documentElement.requestFullscreen?.(); }]],
    window: [['Moonrise', () => openWindow('about')], ['App Store', () => openWindow('store')], ['Terminal', () => openWindow('terminal')]], help: [['Moonrise Help', () => toast('Moonrise Help', 'Press F for full screen. Terminal supports real VFS and MFS state.')] ],
  };
  const p = document.createElement('div'); p.className = 'popup'; p.style.left = Math.max(4, button.getBoundingClientRect().left) + 'px';
  for (const [label, fn] of map[type] || map.system) { const b = document.createElement('button'); b.textContent = label; b.onclick = () => { closeMenus(); fn(); }; p.appendChild(b); }
  document.body.appendChild(p);
}
addEventListener('keydown', e => { if ((e.target as HTMLElement).matches('input,textarea')) return; if (e.key.toLowerCase() === 'f') { if (document.fullscreenElement) void document.exitFullscreen(); else void document.documentElement.requestFullscreen?.(); } if (e.key === 'Escape') closeMenus(); });
function tickClock(): void { const d = new Date(), ds = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'], ms = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']; (document.getElementById('clock') as HTMLElement).textContent = `${ds[d.getDay()]} ${d.getDate()} ${ms[d.getMonth()]}  ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`; }
tickClock(); setInterval(tickClock, 30000);
if (nativeAdapter) {
  try { const mfs = await nativeAdapter.refreshMfs(store.state.mfs); store.update(s => { s.mfs = mfs; }); } catch { /* poll below retries */ }
}
setInterval(() => {
  if (nativeAdapter) {
    void nativeAdapter.refreshMfs(store.state.mfs).then(mfs => store.update(s => { s.mfs = mfs; })).catch(() => {});
    return;
  }
  const result = advanceBackgroundMaintenance(store.state.mfs);
  if (result.completed) { store.update(s => { s.mfs = result.state; }); toast('MFS Background Maintenance', `Pending snapshot cleanup completed; ${result.reclaimedGB.toFixed(1)} GB of unique space became available.`); }
}, 3000);

// Used by automated browser tests and debugging, not exposed as a visible button.
(window as unknown as Record<string, unknown>).__moonrise = {
  store, terminal, openWindow,
  mode: nativeAdapter ? 'native-zfs' : 'web-simulated',
  nativeAdapter,
  cleanupNow: () => terminal.runNow(),
  findSnapshot: (id: string) => findSnapshot(store.state.mfs, id),
  exportStateJson: () => serializeStateExport(store.state),
  parseStateExportText: (text: string) => parseStateExport(text),
  importStateJson: (text: string, skipConfirm = false) => skipConfirm ? importStateJsonText(text, () => true) : importStateJsonText(text),
  downloadStateJson: () => exportStateJsonDownload(),
};

openWindow('about');
openWindow('terminal');
void store.flush();
