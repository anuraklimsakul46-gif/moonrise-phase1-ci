# Moonrise 1.0.2 — 建置與驗證報告

> 本文件依階段累積實測證據。沒有實測過的項目一律標明「未驗證」或「scaffold」，不以模擬後端數字冒充真實 OpenZFS。

## 階段一：既有程式驗證（遠端 GitHub Actions，2026-12-28）

### 執行邊界與建置環境

- 使用者的 MacBook Air M2（macOS）僅用於讀寫檔案、git 提交與呼叫 GitHub API；**未在本機執行測試、npm、映像建置、QEMU、VM 套件安裝或任何 ZFS 指令**。
- 遠端環境：GitHub-hosted standard runners（公開倉庫免費額度，費用 US$0）。
  - 倉庫與執行紀錄：https://github.com/anuraklimsakul46-gif/moonrise-phase1-ci/actions/runs/52291558987
  - 觸發方式：`workflow_dispatch`；被測試的基線 commit：`75fe3c4`。
  - Runner 標籤：`ubuntu-24.04`（x86_64）與 `ubuntu-24.04-arm`（aarch64，原生 ARM64 硬體）。
  - 實測環境輸出（兩種架構）：Ubuntu 24.04 系、kernel `7.0.0-1020-azure`、Python `3.12.3`、GNU bash `5.2.21(1)-release`；Node 由 `actions/setup-node@v5` 指定 `22`。
- 工作流程檔：`.github/workflows/phase1-validate.yml`。

### 實測指令與結果（x86_64 與 ARM64 結果一致）

| 指令 | 結果 | 原始紀錄 |
| --- | --- | --- |
| `cd native && python3 -m unittest discover -s tests -v` | **8 tests OK**（0.548s on x86_64 / 0.540s on ARM64） | `docs/evidence/phase1/native-*-unittest.log` |
| `bash -n vm/scripts/*.sh` ＋ 逐檔 `for f in vm/scripts/*.sh; do bash -n "$f"; done` | **4 個腳本全過**（`download-base.sh`、`provision-target.sh`、`start-qemu.sh`、`verify-target.sh`） | `docs/evidence/phase1/native-*-bash-n.log` |
| `python3 tools/validate_repository.py` | **`Repository validation passed; native tests run: 8`** | `docs/evidence/phase1/native-x86_64-validator.log` |
| `cd web && npm ci` | 成功，安裝 51 個套件（52 audited） | `docs/evidence/phase1/web-*-npm-ci-test.log` |
| `cd web && npm test`（Vitest） | **Test Files 4 passed (4)、Tests 11 passed (11)**（兩種架構皆全過） | `docs/evidence/phase1/web-*-npm-ci-test.log` |
| `cd web && npm run build`（`tsc --noEmit && vite build`） | **成功**（vite 6.4.6，10 modules transformed） | `docs/evidence/phase1/web-*-build.log` |

備註：`bash -n vm/scripts/*.sh` 在 bash 語意下只會語法檢查第一個檔案、其餘當作位置參數；因此 CI 額外逐檔跑 `bash -n "$f"` 確認全部 4 支腳本，並由 `tools/validate_repository.py` 再次逐檔驗證。

### 發現但未隱瞞的項目（留待後續階段處理）

1. **`npm ci` 審計提示**：兩種架構都回報 `3 vulnerabilities (1 moderate, 2 critical)`。這些來自開發期依賴（Vite／Vitest 相依樹），不會被打進瀏覽器執行套件，但後續會在 CI 以 `npm audit --json` 記錄明細，並在鎖檔相容範圍內評估升級，不會為了消數字硬改到破壞測試。
2. **`checksums.sha256` 說明**：根目錄的 `checksums.sha256` 是原始交棒包 41 個檔案的快照清單（解壓時全部核對 OK），後續新增／修改檔案不會去竄改這份原始快照。

### `provision-target.sh` 與 VM 腳本靜態審查（**尚未在 FreeBSD 15.2 實機驗證**）

本階段尚未取得 FreeBSD 15.2 VM 環境，以下為程式碼靜態審查發現的 scaffold 限制，**不代表已完成 FreeBSD 15.2 行為修正，也不代表腳本已完成安裝器驗證**。實機套件名、rc 服務與開機參數將在第二、四階段進入 FreeBSD 15.2 VM 後以 `pkg search`／實際服務測試核實：

1. `provision-target.sh` 安裝清單 `python3 xorg-server xinit openbox chromium openssl` 未在 FreeBSD 15.2 ARM64 實測；`chromium` 在 ARM64 的套件可用性與記憶體負擔待查（階段四要求若 2 GB RAM 太緊改用較輕量 shell 並誠實記錄）。
2. `provision-target.sh` 部署的是 `release/Moonrise-1.0.2-雙擊可用.html`（**純瀏覽器模擬版**），不是接入 `nativeBridge` 的 Web 建置產物；且未建立非 root 桌面 session。這屬於階段三與階段四的核心工作。
3. `provision-target.sh` 產生的 rc 腳本 `moonrise`：
   - 以手寫 `&` 背景啟動 daemon 與 `python3 -m http.server`，沒有受監督的自動重啟、健康檢查或標準 `daemon`／`service` 管理。
   - 未把安裝時的 `DATASET`（`MFS_DATASET`）傳入 daemon 環境，自訂 dataset 時 daemon 會退回預設 `zroot/moonrise`。
   - 目前背景清理是藏在 `list_snapshots()` 的副作用裡（見下點），不是獨立定期維護服務。
4. `mfs.py`／`daemon.py` 讀取路徑有寫入副作用（安全與正確性觀察）：
   - `MFSManager.list_snapshots()` 預設 `run_maintenance=True` 且內部 `apply=True`；因此 CLI `mfs list-snapshots` 與 HTTP **`GET /v1/mfs/snapshots`** 都會在「讀取」時直接刪除到期 ZFS 快照。
   - 目前還沒有獨立的背景維護排程，清理只靠「有人叫用 list_snapshots／打開頁面」觸發。階段三應把 HTTP 讀取改為唯讀（不觸發 compact），並改由受監督的背景維護服務定期執行到期清理。
5. `unique_gb` 估計模型：當 registry 沒有值時，`_reconcile()` 用 `used_bytes`（ZFS snapshot `USED` 欄位）當 `unique_gb`。多個快照共享區塊時 `USED` 不能直接相加當可獨立回收空間；階段二將在真 OpenZFS 上記錄 `zpool list`、`zfs list` 與快照屬性的實測關係，並在報告中如實標註估計模型限制，絕不寫死成 demo 的 184／190.4 GB。
6. `start-qemu.sh` 為開發用前景啟動 scaffold：未指定 `-accel`（KVM 或 TCG）、未把序列埠導向 log／unix socket、以 `exec` 前景佔住終端。在遠端 Linux 建置機實際啟動 FreeBSD ARM64 前，需要補齊可背景運作、可擷取 serial console 與截圖的參數，並確認 `QEMU_EFI.fd` 符合 FreeBSD arm64 官方要求。

---

## 免費無綁卡 ARM64 建置環境可行性探測（2026-12-28）

為回答使用者「不花錢、不綁卡、不碰 8 GB MacBook」的前提下是否有可用環境，實際在 GitHub Actions `ubuntu-24.04-arm` 免費標準 runner 上跑了一次性環境探測（Run ID `52292428935`，結論 `success`；原始紀錄見 `docs/evidence/phase1/arm64-runner-capacity-probe-raw.log`）：

- CPU／記憶體：4 vCPU aarch64（Cobalt 系 ARM64），RAM 15 GiB（可用約 13–14 GiB）＋ Swap 3.0 GiB。
- 磁碟（實測，非文件宣稱值）：`/dev/root` 為 150G NVMe 上的 ext4，`/` 總容量 145G、已用 39G、**可用 106G**（官方文件表格寫的 14 GB SSD 是保守最小保證，實機可用遠大於此）。
- 權限與套件：有 passwordless `sudo`；Ubuntu noble arm64 官方套件庫可安裝 `qemu-system-arm`（`1:8.2.2+ds-0ubuntu1.20`）、`qemu-efi-aarch64`（`2024.02-2ubuntu0.10`）、`qemu-utils`。
- 官方映像來源與下載速度：`https://download.freebsd.org/releases/VM-IMAGES/15.2-RELEASE/aarch64/Latest/FreeBSD-15.2-RELEASE-arm64-aarch64-zfs.raw.xz` 回應 `200 OK`、`Content-Length: 595939448`（約 568 MiB，最後修改時間 2026-12-11）；15 秒試下載了約 135 MB，穩定速率約 **9–10 MB/s**，估計完整下載約 1～1.5 分鐘。
- 已知限制：runner 無 `/dev/kvm`（QEMU 需用同架構 TCG 模擬，速度待實測）；單一 job 最長 6 小時且跑完即銷毀；Actions artifact 在 GitHub Free 有 500 MB 配額疑義，因此跨 job 或交付大型映像應改用 **GitHub Releases**（官方文件：單檔 <2 GiB、單一 release 總容量與頻寬無上限），必要時切分成多個 <2 GiB 分段。
- 以上探測全部在 GitHub 遠端機器執行，使用者 Mac 僅寫入 workflow YAML 與 API 呼叫；探測用臨時 workflow 已從 `main` 移除（歷史 commit 可稽核）。

---

## 階段二：真 OpenZFS 整合測試（進行中／依實測更新）

### 已實測確認的 FreeBSD 15.2 ARM64 VM 與 QEMU 行為（在 GitHub 免費 ARM64 runner 上）

- 官方映像採用 `FreeBSD-15.2-RELEASE-arm64-aarch64-zfs.qcow2.xz`（官方預建 qcow2）：
  - 壓縮檔 `Content-Length` = 596,952,348 bytes（約 569 MiB）；官方 `CHECKSUM.SHA256` 記載 SHA-256 = `757bcdf99c581ac022abc3b8a19ca58df68bbea4cdc64edf9cee6522edceff64`，實測下載核對通過。
  - 解壓後 qcow2（SHA-256 `e451a7b7e3030826bfa0248b5b0b42ac37767ab46356fe629c579b35eb6a50ab`）的 `qemu-img info` **虛擬容量為 6.03 GiB（6,476,595,200 bytes）**、實際磁碟占用約 2.16 GiB（guest 內 `vtbd0` 回報 6176MB / 12,649,600 sectors）。先前郵件提及的「21 GB」與本映像不符，以實測 6.03 GiB 為準。
- QEMU 8.2.2（`-M virt -accel tcg,thread=multi -cpu cortex-a72 -smp 4 -m 4096 -bios /usr/share/qemu-efi-aarch64/QEMU_EFI.fd`，無 `/dev/kvm` 的 TCG 模式）：
  - **首次開機到 `login:` 實測耗時 104.7 秒**（Run `52298974985`），證明 ARM64 原生同架構 TCG 速度可用，比跨架構模擬快得多。
  - `-device virtio-blk-device` 在 `virt` 機器上掛在 virtio-mmio 匯流排，磁碟識別為 **`vtbd0`**，root 掛載自 `zfs:zroot/ROOT/default`；網卡 `virtio-net-device` 識別為 **`vtnet0`**，DHCP 正常取得 `10.0.2.15`；`-device virtio-gpu-pci` 被 `virtio_gpu` 驅動載入（`vtgpu0`）。
  - **序列埠 console 登入行為**：`login:` 後輸入 `root` **不需要密碼直接登入**（`ROOT LOGIN (root) ON ttyu0`）；root 預設 shell 為 **tcsh**（提示字元 `root@freebsd:~ #`），且登入時 `resizewin` 會發送終端查詢並等候數秒逾時。自動化腳本因此改為 `exec /bin/sh` 切換至 POSIX shell 後再設 `PS1` 與 `stty -echo`。
- 開發過程中的 runner 腳本錯誤紀錄（與 FreeBSD 本身無關，已修正）：`serial_bridge.py` 曾誤用不存在的 `selectors.EVENT_ACCEPT` 常數導致 bridge 提前結束，現已改為 `selectors.EVENT_READ` 並加上 loopback 自檢；GitHub Actions 預設環境變數不包含 `GITHUB_TOKEN`，workflow 已明確注入 `${{ github.token }}`。

### 本階段新增或修正的程式項目（附單元測試）

- `mfs`／`MFSManager` 新增 `--pinned` 選項（建立 `status="Pinned"` 且 `cleanup_at=None` 的快照；禁止同時指定 `--cleanup-after`），讓真實 ZFS 上能透過正規 CLI 建立 Pinned 快照以驗證保護規則；新增單元測試 `test_pinned_creation_and_protection`（原生測試從 8 個增至 **9 個**，已在 Linux x86_64/ARM64 CI 通過）。
- `download-base.sh` 新增 `IMAGE_FORMAT=qcow2|raw`（預設 `qcow2` 直接使用官方 qcow2.xz，省去轉檔）；修正原腳本把「壓縮檔的 SHA-256」寫進「解壓後 raw 檔名」的 sidecar 錯誤，現在分別為壓縮檔與解壓後產物產生正確對應的 `.sha256` 檔。

- **sshd 初始狀態與 host key（實測）**：官方 15.2 ZFS VM 映像預設 `sshd_enable="NO"`，且 `/etc/ssh` 尚無 host key 檔案；直接執行 `sysrc sshd_enable=YES && service sshd restart` 會報 `No host key files found` 並回傳 rc=1。正確順序為先 `ssh-keygen -A` 產生 host keys，再啟動 `service sshd start`（`provision-target.sh` 後續也應確保 sshd host keys 已產生）。
- **root pool 空間限制（對階段四極重要）**：官方 `zroot` pool 在 guest 內實測總大小 **4.50 GiB**（ALLOC 2.44G、FREE 2.06G，根檔案系統 `Avail` 約 **1.92 GiB**）。因此階段四若要安裝 Xorg／Openbox／瀏覽器等圖形套件，必須先擴大虛擬磁碟並擴展 GPT/ZFS pool 空間，否則根池空間不足。
- 序列埠自動化補充：FreeBSD tty 在輸入逐字元時即回顯（`stty -echo` 在同列執行前仍會回顯該列），因此提示字元字串（如 `MRSH#`）會誤配對到輸入回顯；改用含 `$?` 的 marker（echo 內容含 `$?` 字面值、實際輸出才是數字）同步後，所有指令回傳碼皆準確取得。

（後續實測結果與原始證據連結將在測試完成後補上。）
