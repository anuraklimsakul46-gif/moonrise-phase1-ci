# Moonrise 狀態 JSON 匯出／匯入格式與未來 FreeBSD 同步對照

適用版本：Moonrise 1.0.2 Web（單檔離線 HTML 與 GitHub Pages 線上版）。所有 Web 端狀態均為 **`web-simulated`** 模式，存放於各自瀏覽器的 IndexedDB，不會自動上傳 GitHub。

## 1. Envelope（`schemaVersion: 1`）

- `format`: `"moonrise-state-export"`，`schemaVersion`: `1`。
- `source`: `{ app: "Moonrise", version: "1.0.2", build: "24B61", mode: "web-simulated", productLabel: "Moonrise 1.0.2" }`。
- `compatibility`: 明記 `filesystemTarget: "staging-only"`、`packageFormat: "web-json-sha256-mrpackage"`、`nativeCompatible: false`、`snapshotNumbersAreReferenceOnly: true`。
- `filesystem.nodes`: 完整 VFS 節點（`path`, `type`, `content`, `mode`, `owner`, `modifiedAt`, `readOnly`）＋每個節點 UTF-8 `content` 的 `sha256`。
- `packages`: `{ packageFormat, nativeCompatible: false, installed: InstalledPackage[] }`（期望套件清單）。
- `mfs`: 目前快照與容量狀態（GB 數字僅供參考）與 `seedSnapshotIds`。
- `operationIntents`: 使用者操作意圖日誌（上限保留最後 500 筆）：
  - `snapshot.create`（`label`, `kind`, `cleanupAfterSec?`, `pinned?`, `localSnapshotId`）
  - `snapshot.scheduleCleanup`（`snapshotId`, `afterSec`）
  - `storage.compactPending`
  - `package.install` / `package.remove`

## 2. 匯入驗證（Web 端）

匯入前完整驗證，任何一項失敗都不會改動原狀態：

1. 檔案大小 ≤ 32 MB、節點 ≤ 20,000、檔案字串總量 ≤ 32 MB。
2. 路徑必須以 `/` 開頭，拒絕 `..`、`.` 段落、連續 `//`、尾斜線（根目錄 `/` 除外）、反斜線與控制字元；禁止重複路徑。
3. 逐節點重算 SHA-256 並比對，不符即拒絕。
4. 套件 manifest 通過 `validateManifest`，且 `packageFormat` 與 `nativeCompatible: false` 標記正確。
5. 驗證通過後顯示預覽（檔案／套件／快照數與匯出時間），使用者確認後才 `store.replace()` 並寫入 IndexedDB。

## 3. 未來同步到真 KimiOS（FreeBSD + OpenZFS + mfs）

工具：`tools/import_state_plan.py`（Python 標準函式庫，輸出 `import-plan.json`、`import-report.txt`，可加 `--write-files` 與 `--execute-simulated` 驗證）。

安全對照規則：

- **檔案（staging-only）**：所有虛擬路徑映射到 `<輸出目錄>/staging/filesystem/<虛擬路徑>`。例如虛擬 `/etc/passwd` 寫入 `staging/filesystem/etc/passwd`，**絕不覆蓋 FreeBSD 的 `/etc/passwd`**。寫入時先驗證 `resolved.is_relative_to(staging_root)`，寫入後再次校驗 SHA-256。
- **套件（格式差異明標）**：Web `.mrpkg` 是 JSON＋SHA-256；原生 `mrpkg` 是 ZIP＋HMAC-SHA256。匯入工具只輸出 `packagePlan.desiredInstalled` 作為期望清單，不產生自動安裝命令；真機安裝需準備正式原生 `.mrpkg` 與簽章金鑰後執行 `mrpkg install`。
- **快照與 compact（意圖重放，非模擬 GB）**：
  - 以 `operationIntents` 產生原生 `mfs` 的 argv 陣列（非 shell 字串拼接）：`create-snapshot`、`schedule-cleanup`、`compact`。
  - `scheduleCleanup` 若指向本次新建的快照，以 `dependsOnStep`／`snapshotRefFromStep` 關聯到對應 `create-snapshot` 步驟，執行時從該步驟 JSON 輸出（`zfs_name`／`id`）代入真實 snapshot id。
  - 預設略過 3 個內建 seed 快照（`com.moonshot.mr.update.20261218-094104`、`com.moonshot.mr.rescue.20261219-031000`、`com.moonshot.mr.daily.20261228-061002`）的清理排程，除非明確加 `--include-seed-targets`。
  - `storage.compactPending` 一律產生 `compact --pending-only --dry-run`（不含 `--apply`），須由管理員檢視 dry-run 結果後手動決定是否實際執行。
  - `pinned` 與 `cleanupAfterSec` 同時出現會直接判定為無效輸入（與原生 `mfs.py` 政策一致）。

用法示例（在安裝 `native` 套件的 FreeBSD 機器上）：

```sh
python3 tools/import_state_plan.py moonrise-state-export-YYYYMMDD-HHMMSS.json \
  --out ./import-out --write-files --execute-simulated
# 檢視 import-out/import-report.txt 與 import-plan.json；--execute-simulated 只用 mfs --simulate 隔離驗證，不碰 ZFS。
```
