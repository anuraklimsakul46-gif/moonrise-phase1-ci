// Runs on remote Linux build runner (never on macOS). Connects over SSH-tunnelled CDP
// to the Chromium instance running on the FreeBSD VM desktop (non-root user moonrise).
const { chromium } = require('playwright-core');
const fs = require('node:fs');

const mode = process.argv[2] || 'ui-check';
const outJson = process.argv[3] || '/tmp/browser-native-result.json';
const screenshotPath = process.argv[4] || '';
const cdpUrl = process.env.CDP_URL || 'http://127.0.0.1:19222';

async function connectBrowser() {
  let lastErr;
  for (let i = 0; i < 40; i++) {
    try {
      return await chromium.connectOverCDP(cdpUrl, { timeout: 5000 });
    } catch (err) {
      lastErr = err;
      await new Promise(r => setTimeout(r, 1500));
    }
  }
  throw lastErr;
}

async function main() {
  const browser = await connectBrowser();
  try {
    const contexts = browser.contexts();
    const context = contexts[0];
    let page = context.pages().find(p => p.url().startsWith('http://127.0.0.1:8080'));
    if (!page) {
      page = await context.newPage();
      await page.goto('http://127.0.0.1:8080/', { waitUntil: 'load', timeout: 60000 });
    }
    await page.bringToFront();
    await page.waitForSelector('.window[data-app="about"]', { timeout: 30000 });

    if (mode === 'mode-only') {
      const modeNow = await page.evaluate(() => window.__moonrise && window.__moonrise.mode);
      const result = { ok: modeNow === 'native-zfs', mode: modeNow, url: page.url() };
      fs.writeFileSync(outJson, JSON.stringify(result, null, 2));
      console.log(JSON.stringify(result));
      if (!result.ok) process.exit(1);
      return;
    }

    if (mode === 'appstore') {
      await page.evaluate(() => window.__moonrise.openWindow('store'));
      await page.waitForSelector('[data-install="archive"]', { timeout: 10000 });
      const dlPromise = page.waitForEvent('download', { timeout: 15000 }).catch(() => null);
      await page.click('[data-install="archive"]');
      await page.waitForFunction(() => window.__moonrise.store.state.installed.some(p => p.manifest.id === 'archive'), { timeout: 60000 });
      const result = await page.evaluate(() => {
        const s = window.__moonrise.store.state;
        return {
          mode: window.__moonrise.mode,
          installedIds: s.installed.map(p => p.manifest.id),
          hasAppDir: s.filesystem.some(n => n.path.startsWith('/Applications/Archive Box.app')),
        };
      });
      await dlPromise;
      await page.evaluate(() => window.__moonrise.openWindow('about'));
      if (screenshotPath) await page.screenshot({ path: screenshotPath });
      result.ok = result.mode === 'native-zfs' && result.installedIds.includes('archive');
      fs.writeFileSync(outJson, JSON.stringify(result, null, 2));
      console.log(JSON.stringify(result));
      if (!result.ok) process.exit(1);
      return;
    }

    // ui-check: verify native-zfs mode, Storage UI, UI button creating real snapshot, JSON isolation
    const initialMode = await page.evaluate(() => window.__moonrise.mode);
    if (initialMode !== 'native-zfs') throw new Error('Expected native-zfs mode, got: ' + initialMode);

    await page.evaluate(() => window.__moonrise.openWindow('about'));
    await page.click('.window[data-app="about"] [data-side="storage"]');
    await page.waitForFunction(() => {
      const el = document.querySelector('.window[data-app="about"] #setContent');
      return el && el.textContent.includes('native-zfs') && el.textContent.includes('zroot/moonrise');
    }, { timeout: 20000 });

    // Open Terminal window via UI and run native mfs list-snapshots by typing keys
    await page.evaluate(() => window.__moonrise.openWindow('terminal'));
    const inputSel = '.window[data-app="terminal"] .tinput';
    await page.waitForSelector(inputSel, { timeout: 10000 });
    await page.click(inputSel);
    await page.fill(inputSel, 'mfs list-snapshots');
    await page.press(inputSel, 'Enter');
    await page.waitForFunction(() => {
      const out = document.querySelector('.window[data-app="terminal"] .termout');
      return out && out.textContent.includes('ZFS SNAPSHOT NAME') && (out.textContent.includes('zroot/moonrise@') || out.textContent.includes('native snapshots on dataset zroot/moonrise'));
    }, { timeout: 20000 });

    // Return to Storage and create a real Pinned snapshot through the UI button
    await page.evaluate(() => window.__moonrise.openWindow('about'));
    await page.click('.window[data-app="about"] [data-side="storage"]');
    const label = process.env.SNAP_LABEL || 'UI Pinned Snapshot';
    const answers = [label, true];
    const dialogHandler = async dialog => {
      const ans = answers.length ? answers.shift() : true;
      await dialog.accept(typeof ans === 'string' ? ans : undefined);
    };
    page.on('dialog', dialogHandler);
    try {
      await page.click('.window[data-app="about"] #setContent [data-action="create-snapshot"]');
      await page.waitForFunction(() => {
        const t = document.querySelector('.toast');
        return t && t.textContent.includes('真實快照已建立');
      }, { timeout: 30000 });
    } finally {
      page.off('dialog', dialogHandler);
    }

    const info = await page.evaluate(() => ({
      mode: window.__moonrise.mode,
      availableGB: window.__moonrise.store.state.mfs.availableGB,
      container: window.__moonrise.store.state.mfs.container,
      snapshotIds: window.__moonrise.store.state.mfs.snapshots.map(s => s.id),
      poolInfo: window.__moonrise.nativeAdapter ? window.__moonrise.nativeAdapter.poolInfo : null,
      hostInfo: window.__moonrise.nativeAdapter ? window.__moonrise.nativeAdapter.hostInfo : null,
    }));

    // Separation check: simulated JSON import must be refused in native-zfs mode
    const importRefused = await page.evaluate(async () => !(await window.__moonrise.importStateJson('{}', true)));

    // Bring Storage settings window to front and maximize Chromium visibility for screenshot
    await page.evaluate(() => window.__moonrise.openWindow('about'));
    await page.click('.window[data-app="about"] [data-side="storage"]');
    await page.waitForTimeout(500);
    if (screenshotPath) await page.screenshot({ path: screenshotPath });

    const createdId = info.snapshotIds.find(id => id.startsWith('zroot/moonrise@'));
    const out = { ok: initialMode === 'native-zfs' && importRefused && Boolean(createdId), initialMode, importRefused, ...info };
    fs.writeFileSync(outJson, JSON.stringify(out, null, 2));
    console.log(JSON.stringify(out));
    if (!out.ok) process.exit(1);
  } finally {
    await browser.close();
  }
}

main().catch(err => { console.error(err && err.stack || String(err)); process.exit(1); });
