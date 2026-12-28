# VM 建置說明（給 Kimi Code）

這些腳本都不應在使用者的 macOS host 上直接跑完整 VM 建置。`download-base.sh` 只下載／解壓檔案，相對安全，但仍建議在遠端建置機執行以保持主機乾淨。

## 建置流程概要

1. 遠端 Linux（優先 ARM64）準備 QEMU、xz、curl、Python 3 與 ssh。
2. 執行 `vm/scripts/download-base.sh`：
   - 預設 `FREEBSD_RELEASE=15.2`、`TARGET_ARCH=arm64`；
   - 下載官方 ZFS raw.xz 與官方 CHECKSUM.SHA256；
   - 核對 SHA-256 後才解壓；
   - 若有 `qemu-img`，轉出 `.raw.qcow2`。
3. 在遠端以 QEMU／libvirt／其他隔離方式啟動一次性 VM。若用 `start-qemu.sh`：
   - ARM64 需要設定 `QEMU_UEFI`（可用 firmware）；
   - 傳入 qcow2 格式映像（腳本使用 `format=qcow2`）；
   - `SSH_PORT` 預設轉發到本機 10022。
4. 將整個 `moonrise-handoff` 專案傳進 VM（例如 `scp -r`），只在 VM 內以 root 執行：
   `MOONRISE_PROVISION=YES sh vm/scripts/provision-target.sh`
5. 依 `HANDOFF_PROMPT.md` 完成非 root 桌面 session、native bridge UI 整合、FreeBSD 15.2 套件名修正與 ZFS 實測。
6. 關機後清理虛擬機資產與暫存私密金鑰（尤其 daemon token、開發者 HMAC key），重新壓縮 qcow2，計算 SHA-256。
7. 在目標規格（Apple Silicon UTM、2048 MB RAM）實際匯入與驗證。建置機測過不等於 UTM 一定通過；若無法直接存取 UTM，至少在報告中區分「QEMU 已驗證」與「UTM 待驗證」。

## 安全重點

- `provision-target.sh` 在非 FreeBSD 或未設 `MOONRISE_PROVISION=YES` 時會拒絕執行。
- `start-qemu.sh` 拒絕相對路徑；不要對任何實體 `/dev/disk*` 傳入。
- `verify-target.sh` 是唯讀 SSH 檢查，不執行 compact。
- 真正的 ZFS 破壞測試請在獨立 `mrtestpool`（檔案型 vdev）進行，避免刪到系統 root pool 快照。
