# Moonrise 1.0.2 — VM 階段交接包

這個資料夾是交給 Kimi Code 的完整工程倉庫，不是給你在 MacBook 上直接建置的東西。

## 給使用者的操作（只有 4 步）

1. 在 Mac 的「下載項目」找到這個 ZIP，按兩下讓 macOS 自動解壓。
2. 打開 **Kimi Code Desktop**，選「Open Folder／開啟資料夾」，選解壓後的 **`moonrise-handoff` 資料夾**（裡面直接看得到 `native`、`vm`、`web` 三個資料夾）。
3. 打開這個資料夾裡的 `HANDOFF_PROMPT.md`，全選複製內容，貼到 Kimi Code 對話並送出。
4. 如果 Kimi Code 說需要遠端建置機、雲端費用或 SSH 權限，它會先問你；你只需決定要不要用，不需要自己安裝 Linux 或 FreeBSD 工具。

> 不要雙擊打開 `web/index.html`（它是未編譯原始碼入口）。你現在就能雙擊使用的是 `release/Moonrise-1.0.2-雙擊可用.html`。

## 倉庫結構

- `web/`：Moonrise Web OS（TypeScript／Vite／Vitest，含狀態引擎、MFS 模擬生命週期、套件系統與 `nativeBridge.ts` 未接入 client）。
- `native/`：Python 原生核心：
  - `moonrise_core/mfs.py`：OpenZFS 後端＋隔離模擬後端、Pending Cleanup 生命週期、Pinned 保護；
  - `moonrise_core/mrpkg.py`：真正 ZIP `.mrpkg`、逐檔 SHA‑256、HMAC 開發者簽章、沙箱 prefix 安裝與依賴保護；
  - `moonrise_core/daemon.py`：只綁 localhost 的 token-authenticated bridge；
  - `moonrise_core/cli.py`：`mfs` 與 `mrpkg` 命令列入口。
- `vm/`：FreeBSD 15.2 官方 ZFS 映像下載與 SHA-256 核對、目標佈署 scaffold、QEMU 啟動 scaffold、唯讀 SSH 驗證腳本。
- `release/`：目前立即可用的單檔離線 Web OS 成品。
- `HANDOFF_PROMPT.md`：完整的 Kimi Code 接棒任務、遠端安全邊界與驗收證據清單。

## 安全原則

- 建置與 ZFS 破壞性測試必須在遠端 disposable VM 中進行。
- 原生套件的安裝／移除以 `--prefix` 指定根目錄，並防止路徑逃逸。
- ZFS 破壞操作要求 `pending_only=True` 與明確 `apply=True`；Pinned／Active 快照受保護。
- VM 桌面應以非 root 使用者運行；交接腳本刻意尚未自動啟動 root Chromium。
