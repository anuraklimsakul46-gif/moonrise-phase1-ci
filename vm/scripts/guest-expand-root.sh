#!/bin/sh
# Expand FreeBSD root GPT partition and OpenZFS pool after the host virtual disk was enlarged.
# Runs ONLY inside a disposable FreeBSD guest as root; refuses macOS or non-root.
set -eu

if [ "$(uname -s)" != "FreeBSD" ]; then
  echo "Refusing: guest-expand-root.sh must run inside FreeBSD." >&2
  exit 2
fi
if [ "$(id -u)" -ne 0 ]; then
  echo "Refusing: root required inside guest." >&2
  exit 3
fi

POOL=$(zpool list -H -o name | awk '$1=="zroot"{print $1; exit}')
POOL=${POOL:-zroot}
echo "=== Before expand: zpool list ==="
zpool list "$POOL"
gpart show vtbd0

PART_LINE=$(gpart show vtbd0 | awk '$4=="freebsd-zfs"{print $1, $2, $3; exit}')
[ -n "$PART_LINE" ] || { echo "Could not locate freebsd-zfs partition on vtbd0" >&2; exit 4; }
START=$(echo "$PART_LINE" | awk '{print $1}')
PART_SECT=$(echo "$PART_LINE" | awk '{print $2}')
IDX=$(echo "$PART_LINE" | awk '{print $3}')

gpart recover vtbd0 || true
TOTAL=$(gpart show vtbd0 | awk '$1=="=>"{for(i=1;i<=NF;i++) if($i=="GPT"){print $(i-2); exit}}')
[ -n "$TOTAL" ] || { echo "Could not parse total GPT sectors" >&2; exit 5; }

# FreeBSD VM image's first-boot autoexpand may already have filled the disk partition and pool.
UNALLOC_AFTER=$((TOTAL - START - PART_SECT))
if [ "$UNALLOC_AFTER" -le 8192 ]; then
  echo "freebsd-zfs partition already reaches end of enlarged disk (unallocated_after=$UNALLOC_AFTER sectors); ensuring pool online."
  zpool set autoexpand=on "$POOL" || true
  zpool online -e "$POOL" "/dev/vtbd0p$IDX" || true
  zpool list "$POOL"
  df -h /
  FREE_BYTES=$(zpool list -H -p -o free "$POOL")
  if [ "$FREE_BYTES" -lt 4000000000 ]; then
    echo "Pool free space too low: $FREE_BYTES bytes" >&2
    exit 7
  fi
  echo "EXPAND_OK (already autoexpanded; pool free=$FREE_BYTES bytes)"
  exit 0
fi

# Handle layouts where a swap partition sits immediately after freebsd-zfs.
SWAP_INFO=$(gpart show vtbd0 | awk '$4=="freebsd-swap"{print $3, $2, $1; exit}')
RECREATE_SWAP="NO"
if [ -n "$SWAP_INFO" ]; then
  S_IDX=$(echo "$SWAP_INFO" | awk '{print $1}')
  S_SIZE=$(echo "$SWAP_INFO" | awk '{print $2}')
  S_START=$(echo "$SWAP_INFO" | awk '{print $3}')
  ZFS_END=$((START + $(echo "$PART_LINE" | awk '{print $2}')))
  if [ "$S_IDX" -gt "$IDX" ] && [ "$S_START" -eq "$ZFS_END" ]; then
    echo "Swap partition index=$S_IDX immediately follows freebsd-zfs; relocating swap to end of disk."
    swapoff "/dev/vtbd0p$S_IDX" || swapoff -a || true
    gpart delete -i "$S_IDX" vtbd0
    RECREATE_SWAP="YES"
  fi
fi

# 2 GiB reserved at disk tail when recreating swap (2 GiB = 4194304 sectors of 512B).
RESERVE=2048
if [ "$RECREATE_SWAP" = "YES" ]; then RESERVE=$((2048 + 4194304)); fi
NEW_SECT=$((TOTAL - START - RESERVE))
OLD_SIZE=$(zpool list -H -p -o size "$POOL")
echo "Partition index=$IDX start=$START new_sectors=$NEW_SECT old_pool_size=$OLD_SIZE"

if [ "$NEW_SECT" -le $((OLD_SIZE / 512)) ]; then
  echo "Partition already fills target size; ensuring zpool online -e ran."
  zpool online -e "$POOL" "/dev/vtbd0p$IDX" || true
else
  PREV_FLAGS=$(sysctl -n kern.geom.debugflags || echo 0)
  if ! gpart resize -i "$IDX" -s "$((NEW_SECT * 512))" vtbd0; then
    echo "Direct gpart resize failed; temporarily setting kern.geom.debugflags=16 for live root resize."
    sysctl kern.geom.debugflags=$((PREV_FLAGS | 16))
    gpart resize -i "$IDX" -s "$((NEW_SECT * 512))" vtbd0
    sysctl kern.geom.debugflags="$PREV_FLAGS"
  fi
  zpool set autoexpand=on "$POOL"
  zpool online -e "$POOL" "/dev/vtbd0p$IDX" || { sleep 2; zpool online -e "$POOL" "/dev/vtbd0p$IDX"; }
fi

if [ "$RECREATE_SWAP" = "YES" ]; then
  gpart add -t freebsd-swap -s 2147483648 vtbd0
  S_NEW_IDX=$(gpart show vtbd0 | awk '$4=="freebsd-swap"{print $3; exit}')
  awk -v ns="/dev/vtbd0p${S_NEW_IDX}" '($3=="swap"){$1=ns} {for(i=1;i<=NF;i++){printf "%s%s", $i, (i<NF?"\t":"\n")}}' /etc/fstab > /tmp/fstab.new && mv /tmp/fstab.new /etc/fstab
  swapon "/dev/vtbd0p$S_NEW_IDX" || true
fi

echo "=== After expand: gpart show, zpool list, swapinfo, df ==="
gpart show vtbd0
swapinfo -h || true
zpool list "$POOL"
NEW_POOL=$(zpool list -H -p -o size "$POOL")
if [ "$NEW_POOL" -le $((OLD_SIZE + 1000000000)) ]; then
  echo "Pool size did not grow as expected ($OLD_SIZE -> $NEW_POOL)" >&2
  exit 6
fi
df -h /
