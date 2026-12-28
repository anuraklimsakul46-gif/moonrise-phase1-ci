# 給 Kimi Code 的交接任務（使用者直接貼這份即可）

你接手的是 **Moonrise 1.0.2（Build 24B61）** 的 VM 階段工程。這不是從零開始：倉庫已有可工作的 Web OS、Python 原生 MFS／MRPackage 工具、本機 API daemon、FreeBSD 15.2 官方映像下載腳本與部分佈署腳本。

## 使用者與硬體背景（必須尊重）

- 使用者幾乎零專業知識，不要要求她自己判讀編譯錯誤或選磁碟。
- 使用者的電腦是 **MacBook Air M2、8 GB RAM**。她只收最終可下載成品、UTM 匯入指南與驗證結果；**不要在你的 Mac host 上建映像、跑 QEMU、跑 pkg、格式化磁碟或做 ZFS 實驗**。
- 若你需要遠端 Linux／FreeBSD 機器、雲端費用、GitHub Actions 或任何會產生費用的資源，先簡短說明預估用途並詢問使用者；不要自行購買或開通。
- 優先使用遠端建置環境。若必須使用 Kimi Code Desktop 的 local 工具，只用來讀寫專案檔案、生成腳本與準備 SSH 任務；遠端指令也必須在明確指定的 disposable VM 內執行。

## 已核實的外部事實

- FreeBSD **15.2-RELEASE** 於 2026-12-15 發布；官方提供 amd64 與 arm64 的 ZFS VM 映像。
- 專案預設官方基礎映像 URL 格式已驗證回應 200（下載腳本亦會核對官方 `CHECKSUM.SHA256`）：
  - `https://download.freebsd.org/releases/VM-IMAGES/15.2-RELEASE/aarch64/Latest/FreeBSD-15.2-RELEASE-arm64-aarch64-zfs.raw.xz`
  - `https://download.freebsd.org/releases/VM-IMAGES/15.2-RELEASE/amd64/Latest/FreeBSD-15.2-RELEASE-amd64-zfs.raw.xz`
- 不要混用過時套件名、隨意猜 FreeBSD rc 服務或無驗證地發布「可開機」聲明。

## 第一階段：先驗證已有程式，不碰主機

1. 閱讀 `README.md`、`docs/ARCHITECTURE.md`、`docs/VERIFIED_BASELINE.md` 和本檔。
2. 執行：
   - `cd native && python3 -m unittest discover -s tests -v`
   - `bash -n vm/scripts/*.sh`
   - 在遠端 Linux 環境對 `web/` 執行 `npm ci && npm test && npm run build`
3. 如果現有腳本與 FreeBSD 15.2 實機行為不符，修正並把原因寫入 `docs/build-report.md`。`vm/scripts/provision-target.sh` 明確標為 scaffold：你不能在未在 FreeBSD 目標機實測前把它視為已完成安裝器。

## 第二階段：真 OpenZFS 整合測試（只在遠端 disposable VM）

在專屬的測試 VM 內，建立**檔案型 vdev 的獨立測試 pool**，名稱例如 `mrtestpool`，並以 `MFS_DATASET=mrtestpool/moonrise` 測試。不要拿目標系統 root pool 做破壞性測試。

必須實測並留下原始輸出：

1. `mfs create-snapshot` 真正產生 `zfs list -t snapshot` 可見的快照。
2. `mfs schedule-cleanup <id> --after 0` 將非 Pinned 快照設為 Pending Cleanup；Pinned 快照排程必須失敗。
3. `mfs compact --pending-only` 預設只預覽，不會刪除任何 ZFS 快照。
4. `mfs compact --pending-only --apply` 只刪除指定 dataset 下、狀態為 Pending Cleanup 的快照；Pinned 與 Active 絕對保留。
5. 用 `zfs list` 證明刪除真的發生；記錄 `mfs status` 前後實測值。**真實系統使用實測 ZFS 數字，不要為了遷就 Web demo 的 184／190.4 GB 而寫假數字。**
6. 測試 `.mrpkg` 在 VM 的沙箱 prefix 下建包、錯金鑰拒絕、竄改拒絕、安裝、依賴保護與移除。

## 第三階段：把 Web 桌面接到真 daemon

`web/src/core/nativeBridge.ts` 只是尚未接入 UI 的 typed client，`native/moonrise_core/daemon.py` 是本機 bridge。你要完成：

1. 建立 `NativeAdapter`，讓 Storage 的 Local Snapshots、終端機 `mfs`、系統管家在 **VM 模式**下讀寫真實 `/v1/mfs/*` 資料。
2. 瀏覽器模式保留現有 IndexedDB 模擬器，讓 Web 版本仍可獨立運作；明確區分 `web-simulated` 與 `native-zfs` mode，不可把兩邊資料混成一套。
3. daemon token 不得寫進公開原始碼或印進 log。VM 內透過權限受控的本機設定注入頁面；bridge 必須繼續拒絕未授權請求與未知 Origin。
4. 背景維護在 VM 內由受監管的服務定期執行，不能依賴「使用者剛好重新打開 Storage 頁面」才清理。重開 VM 後狀態仍與 ZFS 真實快照一致。
5. daemon 的 HTTP compact 預設不可直接刪除 ZFS；只有在本機 bridge 明確啟用後且走相同 Pinned／Pending policy 才能執行。優先由後台維護服務處理排程，不需要給 UI 任意 compact 權限。
6. 桌面終端若尚未接真 PTY，必須在驗收報告中明寫。理想結果是 VM 終端提供真 PTY／允許範圍內的本機命令，而非假輸出；不可開放無限制 root shell 給網路介面。

## 第四階段：FreeBSD 15.2 ARM64 桌面映像

- 目標：**在 UTM 於 Apple Silicon Mac 上以約 2 GB RAM 可開機的 ARM64 VM**。
- 不要安裝或修改使用者 macOS；所有建置在遠端。
- 建置環境建議使用 ARM64 原生 Linux／FreeBSD 以加快構建；若只能在 x86_64 用 TCG 模擬，要預期很慢並記錄耗時。
- 桌面需使用**非 root 使用者 session**。`provision-target.sh` 目前只佈署核心與 rc 骨架，還沒完成非 root 桌面 session。
- 修正並驗證 FreeBSD 15.2 的套件名、rc 腳本、圖形啟動方式、locale 與字體。若完整 Chromium 對 2 GB RAM 太吃緊，改用較輕量的本機 shell 或在報告中明確解釋記憶體限制與實測結果。
- 保留 Moonrise 品牌設定：Moonshot AI、Moonrise 1.0.2、Build 24B61、MFS（底層 OpenZFS）、系統管家、App Store 與 Moonrise HD。
- 不可在登入後自動以 root 身分跑桌面或 Chromium。

## 最終必交給使用者的可下載成品

全部放在 `dist/`（壓縮包也可以，但請讓使用者容易找到）：

1. `Moonrise-1.0.2-FreeBSD15.2-arm64.qcow2.xz`（若因技術原因改其他格式，必須附上與 UTM 相容的證明）
2. `Moonrise-1.0.2-FreeBSD15.2-arm64.sha256`
3. `Moonrise-1.0.2-UTM安裝指南.html`：繁體中文、零專業知識使用者可照做的 UTM 匯入步驟，清楚寫 RAM 設 2048 MB、CPU、網路與啟動方式；每個按鈕名稱需與目前 UTM 介面核實
4. `verification-report.json` 與 `docs/build-report.md`：包含建置環境、映像來源 SHA‑256、實際 ZFS 指令輸出、套件測試結果、啟動時間、桌面 RAM 使用與未完成項目
5. 實機證據截圖 PNG：開機桌面、真 ZFS 快照與 `mfs status` 同畫面、套件安裝成功畫面

## 誠實與驗收規則

- 沒在 VM 實際開機過，不准寫「可開機成品」。
- 沒有成功截圖、SHA‑256 與驗證報告，不准宣稱完成。
- 如果遠端資源、費用或工具權限阻塞，停下來向使用者說明**最少需要什麼**，同時交付已完成部分與可直接接續的腳本；不要改用假資料湊出綠色報告。
- 最後用繁體中文給使用者一份不超過 10 點的簡短交付說明：下載哪幾個檔、UTM 怎麼開、怎樣證明它連的是真 ZFS。
