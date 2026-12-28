#!/bin/sh
# Downloads an official FreeBSD 15.2 ZFS VM image and verifies the official SHA-256.
# Never writes to a block device. All output stays inside vm/cache or a specified build dir.
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
OUT_DIR=${1:-"$ROOT/cache"}
RELEASE=${FREEBSD_RELEASE:-15.2}
ARCH=${TARGET_ARCH:-arm64}
BASE=https://download.freebsd.org/releases/VM-IMAGES

case "$ARCH" in
  arm64|aarch64) ARCH_DIR=aarch64; NAME_ARCH=arm64-aarch64 ;;
  amd64|x86_64)  ARCH_DIR=amd64;  NAME_ARCH=amd64 ;;
  *) echo "Unsupported TARGET_ARCH: $ARCH (use arm64 or amd64)" >&2; exit 2 ;;
esac

FILENAME="FreeBSD-${RELEASE}-RELEASE-${NAME_ARCH}-zfs.raw.xz"
URL="${BASE}/${RELEASE}-RELEASE/${ARCH_DIR}/Latest/${FILENAME}"
mkdir -p "$OUT_DIR"

echo "Downloading official FreeBSD image: $URL"
curl -fL --retry 3 --connect-timeout 20 "$URL" -o "$OUT_DIR/$FILENAME"
curl -fL --retry 3 --connect-timeout 20 "${BASE}/${RELEASE}-RELEASE/${ARCH_DIR}/Latest/CHECKSUM.SHA256" -o "$OUT_DIR/CHECKSUM.SHA256.$RELEASE"

EXPECTED=$(awk -v f="$FILENAME" 'index($0, "SHA256 (" f ")") == 1 { print $NF }' "$OUT_DIR/CHECKSUM.SHA256.$RELEASE" | head -1)
[ -n "$EXPECTED" ] || { echo "Checksum entry for $FILENAME not found" >&2; exit 3; }
if command -v sha256sum >/dev/null 2>&1; then
  ACTUAL=$(sha256sum "$OUT_DIR/$FILENAME" | awk '{print $1}')
else
  ACTUAL=$(shasum -a 256 "$OUT_DIR/$FILENAME" | awk '{print $1}')
fi
[ "$EXPECTED" = "$ACTUAL" ] || { echo "SHA-256 mismatch: expected $EXPECTED, got $ACTUAL" >&2; exit 4; }

RAW="$OUT_DIR/FreeBSD-${RELEASE}-${ARCH}-zfs.raw"
xz -dc "$OUT_DIR/$FILENAME" > "$RAW.partial"
mv "$RAW.partial" "$RAW"

if command -v qemu-img >/dev/null 2>&1; then
  qemu-img convert -f raw -O qcow2 "$RAW" "$RAW.qcow2"
  echo "Created: $RAW.qcow2"
fi
echo "Verified raw image: $RAW"
echo "$EXPECTED  $RAW" > "$RAW.sha256"
