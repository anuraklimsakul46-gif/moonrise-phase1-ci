# 架構與凍結設定

## 產品層次

1. **Web-simulated mode**：瀏覽器 IndexedDB 中的 MFS 模擬狀態與 VFS；供桌面展示、設計驗證與無原生環境測試。
2. **Native VM mode**（交棒任務）：Web UI 透過 `nativeBridge.ts` 呼叫本機 daemon，讀取真實 OpenZFS snapshot 與 `zpool` 空間；兩種模式必須顯式區分。

## MFS 與 OpenZFS 映射

- MFS 是產品層名稱；底層不聲稱重新發明一個檔案系統，而是 OpenZFS 管理層。
- ZFS snapshot 名稱：`${dataset}@<id>`；所有操作強制限制於設定的 dataset prefix。
- `referenced_gb`：snapshot 參照資料估計；共享區塊時不可直接相加當實際占用。
- `unique_gb`：移除後預估可回收的獨佔空間估計。正式版必須以 ZFS 可驗證的統計方式或明確標示的估計模型產生，不可寫死。
- `Pinned`：永不自動清理、不允許 schedule-cleanup。
- `Pending Cleanup`：具有 `cleanup_at`；到期後由背景維護刪除。
- `Active`：正常保留，不被 `compact --pending-only` 觸碰。

## 安全模型

- `mfs` CLI 使用 `subprocess.run(list)` 而非 shell，拒絕含控制字元的 ZFS 識別字。
- `compact` 沒有 `--pending-only` 會拒絕；沒有 `--apply` 預設 dry-run。
- MRPackage 是 ZIP：只允許 `manifest.json` 與 `payload/`；拒絕 symlink、絕對路徑與 `..`。
- 套件簽章採開發者 HMAC-SHA256（密鑰 0600）。這是誠實的對稱金鑰模型，不冒充公開金鑰基礎設施。正式發布若需要第三方發行商信任，交棒階段應評估 Ed25519 簽章與金鑰輪換。
- 套件安裝先驗證全部檔案與依賴，再寫入同目錄暫存資料夾，最後交換目錄；`--prefix` 不能由遠端 HTTP 請求指定。
- daemon 只綁 `127.0.0.1`，要求 Bearer token 與允許 Origin；HTTP compact 預設無法實際刪除 ZFS。

## 套件邊界

- `.mrpkg` 是 Moonrise 應用包格式，不等同 FreeBSD `pkg` 套件。FreeBSD 系統程式（X server、Python、瀏覽器）由 `pkg` 在 VM 內建置安裝；使用者 App 由 `.mrpkg` 管理。不要讓第三方 `.mrpkg` 任意呼叫 root `pkg`。
