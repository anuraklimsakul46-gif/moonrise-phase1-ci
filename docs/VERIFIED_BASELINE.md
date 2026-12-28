# 已驗證基線（2026-12-28）

## 在雲端沙箱實際完成

### Web OS

- `npm run build`（含 `tsc --noEmit`）成功。
- 11 個 Vitest 測試全過。
- Chromium 真實操作測試通過：套件下載與依賴安裝、重新匯入更新、竄改拒絕、依賴保護、VFS 檔案操作、背景快照清理與跨頁面重新載入。
- 單檔離線 HTML 以 `file://` 直接開啟，不需伺服器；安裝與清理後刷新狀態仍在，console error 為 0。

### Python 原生核心

以 `python3 -m unittest discover -s tests -v` 測試（無需第三方套件）：

- MFS 模擬池生命週期、共享區塊與獨佔區塊區分、Pinned 保護、非到期不回收；
- ZFS identifier 與跨 dataset 防護；
- MRPackage 正確簽章與金鑰、竄改拒絕、錯誤金鑰拒絕、依賴保護、沙箱 prefix 安裝與移除；
- daemon 本機 health 可達、無 token 401、正確 token＋允許 Origin 成功。

另以**真實 CLI subprocess 流程**驗證：
- `mfs` seed → `compact --pending-only --apply --now` → `status`：6.4 GB 回收、可用空間 184 → 190.4 GB、剩餘兩快照。
- `mrpkg` key 生成 → build → install → remove 全過。

## 尚未在本地完成／不能冒稱已完成

- 本機是 Linux，沒有執行真實 OpenZFS `zfs`／`zpool` 指令；ZFS backend 只做了程式結構與安全參數檢查。必須在 FreeBSD 目標 VM 實測。
- 尚未下載或啟動 FreeBSD VM 映像，因此**目前沒有可宣稱已開機成功的 Moonrise VM 映像**。
- `provision-target.sh` 是經 `bash -n` 驗證的佈署 scaffold，尚未在 FreeBSD 15.2 實機驗證套件名與服務啟動。
- Web UI 尚未接入 `nativeBridge.ts`；目前 Web 桌面與 Python daemon 是兩個各自可測試、但尚未整合的層。
- 官方 FreeBSD 15.2 ZFS 映像 URL 已以 HTTP HEAD 驗證回應 200（arm64 與 amd64）；完整下載與官方 CHECKSUM.SHA256 核對由 `vm/scripts/download-base.sh` 在建置機執行。

## 官方來源

- FreeBSD 15.2 發布公告：https://www.freebsd.org/releases/15.2R/announce/
- FreeBSD 下載與映像類型說明：https://www.freebsd.org/where/
