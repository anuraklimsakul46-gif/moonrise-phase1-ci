#!/usr/bin/env python3
"""Generate Moonrise-1.0.2-UTM安裝指南.html (Traditional Chinese, zero-experience friendly).

Button names are cross-checked against UTM official documentation and UTM Swift source:
- Main list card button: "Run"
- Wizard: "+" -> "Virtualize" / "Emulate" -> "Continue" / "Save"
- QEMU settings pages: "System", "QEMU" ("UEFI Boot", "Use Hypervisor"), "Display", "Drives" ("New…", "Import…", "Browse…"), "Network"
- UTM docs note Apple backend Drive import accepts raw images only; QEMU backend supports qcow2 import.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import re

TEMPLATE = """<!doctype html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Moonrise 1.0.2 — UTM 安裝指南</title>
<style>
body{{font-family:-apple-system,BlinkMacSystemFont,"PingFang TC","Helvetica Neue",sans-serif;max-width:820px;margin:32px auto;padding:0 22px;line-height:1.72;color:#1d2a2e;background:#faf9f5}}
h1{{font-size:26px;color:#18262b;margin-bottom:6px}} h2{{font-size:20px;color:#23474c;margin-top:32px;border-bottom:2px solid #d9e5e3;padding-bottom:6px}}
h3{{font-size:16px;margin-top:20px;color:#2b5358}}
.card{{background:#fff;border:1px solid #dde4e2;border-radius:12px;padding:16px 20px;margin:14px 0}}
.good{{border-left:5px solid #2f7378;background:#f1f7f6}}
.warn{{border-left:5px solid #c4772d;background:#fdf6ec}}
code{{background:#ecefeb;padding:2px 6px;border-radius:5px;font-family:ui-monospace,Menlo,monospace;font-size:13px;word-break:break-all}}
pre{{background:#1b292e;color:#d8ece8;padding:12px 14px;border-radius:8px;overflow:auto;font-size:13px}}
ol,ul{{padding-left:24px}} li{{margin-bottom:7px}}
.tag{{display:inline-block;background:#dcecea;color:#245c61;font-weight:600;border-radius:6px;padding:1px 8px;font-size:13px}}
table{{width:100%;border-collapse:collapse;background:#fff}} td,th{{border:1px solid #dfe6e4;padding:8px 10px;text-align:left;font-size:14px}} th{{background:#eef4f3}}
.small{{font-size:13px;color:#566467}}
</style>
</head>
<body>
<h1>Moonrise 1.0.2（FreeBSD 15.2 ARM64）UTM 安裝指南</h1>
<p>Moonshot AI · Build 24B61 · 底層檔案系統：OpenZFS（產品名稱 MFS）· 專為 Apple Silicon Mac 設計</p>

<div class="card good">
<b>最推薦給零背景使用者的路線：下載「方法一」的 <code>.utm.zip</code></b><br>
裡面已經幫你設定好：RAM <b>2048 MB（2048 MiB）</b>、4 個 CPU 核心、ARM64（<code>aarch64</code>）、UEFI 開機、VirtIO 磁碟與網卡、<code>virtio-gpu-pci</code> 顯示卡、Shared Network。你只要解壓後按兩下、按 <code>Run</code> 就能開機。
</div>

<div class="card warn">
<b>關於你的 8 GB RAM MacBook：</b>這台虛擬機只吃約 <b>2 GB</b> 記憶體，8 GB 的 Mac 跑得動。<br>
但你的硬碟要預留空間：壓縮包約 <b>{{zip_size_mb}} MB</b>，解壓後虛擬硬碟檔（qcow2）加上 UTM 套件包會佔幾 GB 到十幾 GB，建議 Mac 至少有 <b>20 GB</b> 可用硬碟空間再解壓。
</div>

<h2>準備：安裝 UTM（免費）</h2>
<ul>
<li>到 UTM 官網 <code>https://mac.getutm.app</code> 下載免費版 UTM（開源軟體；Mac App Store 上付費的是贊助開發者版，功能一樣）。</li>
<li>把 UTM 拖進「應用程式（Applications）」資料夾並開啟一次。你的 macOS 版本支援最新 UTM。</li>
</ul>

<h2>方法一（推薦，最省事）：直接用打包好的 <code>.utm.zip</code></h2>
<ol>
<li>到 GitHub Release 頁下載 <code>Moonrise-1.0.2-FreeBSD15.2-arm64-UTM.zip</code> 與 <code>Moonrise-1.0.2-FreeBSD15.2.sha256</code>（雜湊值見文末）。</li>
<li>在「下載項目」找到這個 zip，<b>按兩下</b>讓 macOS 自動解壓，得到 <code>{{bundle_name}}</code>。</li>
<li>對 <code>{{bundle_name}}</code> <b>按兩下</b>（或在 UTM 上方選單 <code>File</code> → <code>Open…</code> 選它），UTM 就會把機器加入清單。</li>
<li>在 UTM 主畫面選這台機器，按卡片或工具列上的 <code>Run</code>（三角形 ▶）按鈕。</li>
<li>第一次開機會自動以非 root 使用者 <code>moonrise</code> 登入桌面，並啟動視窗管理器與瀏覽器載入 Moonrise 桌面（網址 <code>http://127.0.0.1:8080</code>）。</li>
</ol>

<h2>方法二：下載單一 <code>.qcow2.xz</code> 映像手動匯入</h2>
<ol>
<li>下載 <code>Moonrise-1.0.2-FreeBSD15.2-arm64.qcow2.xz</code> 和 SHA-256 檔。</li>
<li><b>解壓 <code>.xz</code>：</b>macOS 內建「封存工具程式」不能解 <code>.xz</code>。請到 Mac App Store 下載免費的 <b>The Unarchiver</b>，安裝後對 <code>.qcow2.xz</code> 按右鍵 → <code>開啟方式（Open With）</code> → 選 <b>The Unarchiver</b>，就會解出 <code>Moonrise-1.0.2-FreeBSD15.2-arm64.qcow2</code>。（若你平常用 Homebrew，也可以在終端機執行 <code>xz -dk Moonrise-1.0.2-FreeBSD15.2-arm64.qcow2.xz</code>。）</li>
<li>打開 UTM，按主畫面左上角 <code>+</code> 開啟建立精靈。</li>
<li>選 <code>Emulate</code>（這會使用 QEMU 後端；<b>不要</b>選只用 Apple Virtualization 的模式，因為 Apple 後端的磁碟匯入只吃 raw 格式）。</li>
<li>接下來精靈步驟（按 <code>Continue</code> 前進，最後按 <code>Save</code>）：
  <ul>
  <li>架構（Architecture）：選 <code>aarch64</code>（這是 Apple Silicon 原生架構）。</li>
  <li>系統類型：若詢問作業系統類別選 Linux 或其他（FreeBSD 相容設定已在下一步指定），確保 <code>Use Apple Virtualization</code> 是<b>取消勾選</b>。</li>
  <li>記憶體與 CPU：記憶體（RAM / Memory）填 <code>2048</code> <code>MiB</code>，CPU 核心（Cores）填 <code>4</code>。</li>
  <li>開機映像（Boot ISO）：這一步先不要掛載 ISO，按 <code>Continue</code> 跳過。</li>
  <li>硬碟空間：先隨意填一個數字通過精靈（下一步我們會把這顆預設空硬碟換掉）。</li>
  </ul></li>
<li>建好後在 UTM 主畫面<b>不要急著開機</b>：按 <b>Settings</b>（設定／滑桿圖示）打開設定頁，左側選 <code>Drives</code>：
  <ul>
  <li>先選到剛才精靈建立的那顆空白硬碟，按下方 <code>Delete</code> 刪掉它（只刪這台 VM 的空碟，不影響 Mac 其他檔案）。</li>
  <li>按左下 <code>New…</code>，在彈出選單選磁碟（Image type: <code>Disk Image</code>、Interface: <code>VirtIO</code>）並按 <code>Import…</code>，選擇你剛解壓的 <code>.qcow2</code>。UTM 會把它複製進 VM 的資料目錄。</li>
  </ul></li>
<li>再核對其他設定頁（按鈕名稱與 UTM 官方文件一致）：
  <table>
  <tr><th>設定頁</th><th>要設定的值</th></tr>
  <tr><td><code>System</code></td><td>Architecture 為 <code>aarch64</code>、Target <code>virt</code>；RAM / Memory 填 <code>2048</code>（單位 <code>MiB</code>）；CPU Cores <code>4</code></td></tr>
  <tr><td><code>QEMU</code></td><td>勾選 <code>UEFI Boot</code>（UEFI 開機）與 <code>Use Hypervisor</code>（原生虛擬化加速）</td></tr>
  <tr><td><code>Display</code></td><td>顯示卡選 <code>virtio-gpu-pci</code>（如果預設是 <code>virtio-gpu-gl-pci</code> 且開機黑屏，改成 <code>virtio-gpu-pci</code>）</td></tr>
  <tr><td><code>Network</code></td><td>模式選 <code>Shared Network</code>（Shared），硬體選 <code>virtio-net-pci</code></td></tr>
  </table>
</li>
<li>按 <code>Run</code> 啟動。</li>
</ol>

<h2>開機後長什麼樣？怎樣證明連的是「真 ZFS」？</h2>
<ol>
<li><b>看模式標籤：</b>開機後會直接進入 Moonrise 桌面。點 Dock 第一個黑底圖示（System Settings）→ <code>Storage</code>，頁面上方應顯示綠色標示 <code>native-zfs · 真實 OpenZFS 後端（MFS daemon）</code>，Dataset 是 <code>zroot/moonrise</code>。<b>如果顯示 <code>web-simulated</code> 就是連錯了</b>（例如在一般 Mac 瀏覽器開離線 HTML 就是模擬模式，本來就不會碰真 ZFS）。</li>
<li><b>建立真實快照：</b>按 Storage 頁的 <code>＋ 建立快照</code>，給個名字並選擇是否 Pinned。建立後清單會出現以 <code>zroot/moonrise@</code> 開頭的真實 ZFS 快照名稱（不是模擬編號），容量也會顯示 zpool 實測值，不是網頁 demo 的假 GB 數字。</li>
<li><b>用終端機交叉驗證：</b>開桌面的 Terminal，輸入：
<pre>mfs status
mfs list-snapshots
zpool list
zfs list -t snapshot</pre>
前兩個指令透過本機 daemon 讀真實 <code>/v1/mfs/*</code>；後兩個透過「允許範圍內的本機非 root 指令橋」執行。在真 FreeBSD 裡 <code>zfs list -t snapshot</code> 會看到跟 Storage 頁面一樣的快照。</li>
<li><b>測試背景自動清理：</b>終端機輸入 <code>mfs create-snapshot testclean --cleanup-after 30</code>，等 30 秒以上（就算你把 Storage 頁關掉也一樣會清），再輸入 <code>mfs list-snapshots</code> 就看不到它了——這是由受監督的背景服務自動清掉的，不靠你開頁面。Pinned 快照則不會被排程或刪除（會回報拒絕）。</li>
<li><b>系統管家：</b>系統管家在 native-zfs 模式只會顯示真實快照統計，清理按鈕做的是 dry-run 預覽（HTTP compact 被政策禁止直接刪除 ZFS 快照）。</li>
</ol>

<h2>帳號、密碼與基本設定</h2>
<ul>
<li>桌面自動登入的非 root 使用者帳號：<code>moonrise</code>，密碼：<code>moonrise</code>（不在 wheel 群組，不能 su 成 root；桌面、視窗管理器與 Chromium 全部以這個使用者身分運行）。</li>
<li>root 的網路 SSH 登入已停用（<code>PermitRootLogin no</code>）。</li>
<li>虛擬機網路走 UTM Shared Network（NAT），一般上網由 UTM 自動配置 DHCP。</li>
</ul>

<h2>如果遇到開機卡住或黑屏</h2>
<ul>
<li>先試著把 UTM 視窗關掉重開一次 <code>Run</code>。</li>
<li>若一直卡在 UEFI 或開機畫面：在 VM Settings 的 <code>QEMU</code> 頁<b>取消勾選</b> <code>Use Hypervisor</code>（改用模擬模式，速度較慢但相容性最高），存檔後再按 <code>Run</code>。</li>
<li>若進到桌面但瀏覽器畫面黑：到設定 <code>Display</code> 把顯示卡從其他選項改成 <code>virtio-gpu-pci</code>。</li>
<li>解決不了就把畫面截圖存下來交給我，我可以從原始紀錄協助判斷，不用你自己讀錯誤訊息。</li>
</ul>

<h2>驗證狀態（誠實說明）與檔案雜湊</h2>
<p>本映像已在 GitHub Actions 免費 ARM64 建置機上的 QEMU 以 <b>2048 MB RAM</b>、唯讀 <code>-snapshot</code> 覆蓋層完整開機驗證（含真 OpenZFS 快照建立、背景維護清理、Pinned 保護、HTTP compact 政策、非 root Chromium 桌面與套件安裝）。因為我們不在你的 MacBook 上安裝或啟動 VM，<b>UTM on macOS 標註為「UTM 待驗證」</b>（QEMU 已驗證、UTM 待你在本機開箱確認）。</p>
<ul>
<li>完整建置報告與原始指令輸出：<code>verification-report.json</code> 與 <code>docs/build-report.md</code>（隨 Release 提供）。</li>
<li>Release 頁面：{{release_url}}</li>
<li>CI 建置執行記錄：{{run_url}}</li>
<li>UTM zip 內 qcow2（原始磁碟）SHA-256：<code>{{image_inner_qcow2_sha256}}</code></li>
</ul>
<pre>{{zip_sha256}}  Moonrise-1.0.2-FreeBSD15.2-arm64-UTM.zip
{{qcow2_sha256}}  Moonrise-1.0.2-FreeBSD15.2-arm64.qcow2.xz</pre>
<p class="small">若要核對 SHA-256（非必要）：在 Mac 的「終端機」輸入 <code>shasum -a 256 </code>（後面加一個空格），把下載的檔案拖進終端機視窗後按 Enter，比對輸出的字串是否與上面一致。</p>
</body>
</html>
"""


def render_guide(mapping: dict[str, str]) -> str:
    html = TEMPLATE
    for key, value in mapping.items():
        html = html.replace('{{' + key + '}}', value)
    if re.search(r'\{\{[a-z_0-9]+\}\}', html):
        raise ValueError(f'Unfilled template placeholder remains: {re.findall(r"\\{\\{[a-z_0-9]+\\}\\}", html)[:3]}')
    # Unescape CSS double-braces intentionally used in template formatting
    html = html.replace('{{', '{').replace('}}', '}')
    return html


def write_guide(path: Path, mapping: dict[str, str]) -> None:
    full = {
        'bundle_name': 'Moonrise-1.0.2-FreeBSD15.2-arm64.utm',
        'zip_sha256': '',
        'qcow2_sha256': '',
        'zip_size_mb': '',
        'run_url': '',
        'release_url': '',
        'image_inner_qcow2_sha256': '',
        **mapping,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_guide(full), encoding='utf-8')


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('--zip-sha256', default='0' * 64)
    ap.add_argument('--qcow2-sha256', default='0' * 64)
    ap.add_argument('--zip-size-mb', default='0')
    ap.add_argument('--run-url', default='https://github.com/anuraklimsakul46-gif/moonrise-phase1-ci/actions')
    ap.add_argument('--release-url', default='https://github.com/anuraklimsakul46-gif/moonrise-phase1-ci/releases')
    ap.add_argument('--inner-qcow2-sha256', default='0' * 64)
    args = ap.parse_args()
    write_guide(args.out, {
        'zip_sha256': args.zip_sha256, 'qcow2_sha256': args.qcow2_sha256,
        'zip_size_mb': args.zip_size_mb, 'run_url': args.run_url,
        'release_url': args.release_url, 'image_inner_qcow2_sha256': args.inner_qcow2_sha256,
    })
    print('Wrote guide:', args.out)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
