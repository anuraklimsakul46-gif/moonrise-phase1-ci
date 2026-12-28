#!/bin/sh
# Development-only launcher. Pass a disposable qcow2/raw image path; never pass a host device.
set -eu
IMAGE=${1:-}
[ -n "$IMAGE" ] || { echo "Usage: $0 /absolute/path/to/disposable.img.qcow2 [ram_mb]" >&2; exit 2; }
case "$IMAGE" in /*) ;; *) echo "Pass an absolute image path." >&2; exit 2;; esac
[ -f "$IMAGE" ] || { echo "Image not found: $IMAGE" >&2; exit 3; }
ARCH=${TARGET_ARCH:-arm64}
RAM=${2:-3072}
MONITOR_PORT=${MONITOR_PORT:-55555}
SSH_PORT=${SSH_PORT:-10022}
mkdir -p .moonrise-run

if [ "$ARCH" = "arm64" ] || [ "$ARCH" = "aarch64" ]; then
  BIN=${QEMU_BIN:-qemu-system-aarch64}
  UEFI=${QEMU_UEFI:-}
  if [ -z "$UEFI" ]; then
    for candidate in /usr/share/qemu-efi-aarch64/QEMU_EFI.fd /usr/share/qemu/edk2-aarch64-code.fd /opt/homebrew/share/qemu/edk2-aarch64-code.fd /usr/local/share/qemu/edk2-aarch64-code.fd; do
      [ -f "$candidate" ] && UEFI=$candidate && break
    done
  fi
  [ -n "$UEFI" ] && [ -f "$UEFI" ] || { echo "AArch64 UEFI firmware not found. Set QEMU_UEFI to a valid firmware file." >&2; exit 4; }
  exec "$BIN" -M virt -cpu cortex-a72 -smp 4 -m "$RAM" -bios "$UEFI" \
    -drive "if=virtio,format=qcow2,file=$IMAGE" -device virtio-gpu-pci -device virtio-keyboard-pci \
    -device virtio-net-pci -netdev "user,id=net0,hostfwd=tcp:127.0.0.1:${SSH_PORT}-:22" \
    -qmp "unix:.moonrise-run/qmp.sock,server=on,wait=off"
else
  BIN=${QEMU_BIN:-qemu-system-x86_64}
  exec "$BIN" -M q35 -smp 4 -m "$RAM" -drive "if=virtio,format=qcow2,file=$IMAGE" \
    -device virtio-gpu-pci -device virtio-net-pci -netdev "user,id=net0,hostfwd=tcp:127.0.0.1:${SSH_PORT}-:22" \
    -qmp "unix:.moonrise-run/qmp.sock,server=on,wait=off"
fi
