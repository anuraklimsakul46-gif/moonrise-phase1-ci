#!/bin/sh
# Run INSIDE an isolated disposable FreeBSD VM, never on a user's macOS host.
# Requires explicit MOONRISE_PROVISION=YES. This script is a handoff scaffold: Kimi Code must
# verify package names and boot services inside the selected FreeBSD release before release.

set -eu

if [ "$(uname -s)" != "FreeBSD" ]; then
  echo "Refusing: provision-target.sh must run inside FreeBSD, not the build host." >&2
  exit 2
fi
if [ "${MOONRISE_PROVISION:-}" != "YES" ]; then
  echo "Dry refusal: set MOONRISE_PROVISION=YES only inside the disposable FreeBSD target VM." >&2
  exit 3
fi
if [ "$(id -u)" -ne 0 ]; then
  echo "Root is required inside the VM to install packages and services." >&2
  exit 4
fi

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
DATASET=${MFS_DATASET:-zroot/moonrise}
POOL=${DATASET%%/*}

# Refuse unknown pools unless explicitly allowed; target must be ZFS-backed.
zfs list "$POOL" >/dev/null 2>&1 || { echo "Pool $POOL not found; this scaffold expects a ZFS VM image." >&2; exit 5; }
if ! zfs list "$DATASET" >/dev/null 2>&1; then
  zfs create -o mountpoint=/usr/local/mfs-data "$DATASET"
fi

# Package names are resolved on the target. If any name differs on a new FreeBSD release,
# update this list after checking `pkg search`, then record the result in docs/build-report.md.
pkg update -f
pkg install -y python3 xorg-server xinit openbox chromium openssl

mkdir -p /usr/local/lib/moonrise /usr/local/www/moonrise /usr/local/etc/moonrise /var/db/moonrise /var/log/moonrise
cp -R "$ROOT/native/moonrise_core" /usr/local/lib/moonrise/
cp "$ROOT/release/Moonrise-1.0.2-雙擊可用.html" /usr/local/www/moonrise/index.html

cat > /usr/local/sbin/mfs <<'EOF'
#!/bin/sh
PYTHONPATH=/usr/local/lib/moonrise exec /usr/local/bin/python3 -m moonrise_core.cli "$@"
EOF
cat > /usr/local/sbin/mrpkg <<'EOF'
#!/bin/sh
PYTHONPATH=/usr/local/lib/moonrise exec /usr/local/bin/python3 -c 'import sys; from moonrise_core.cli import mrpkg_main; sys.exit(mrpkg_main())' "$@"
EOF
chmod 755 /usr/local/sbin/mfs /usr/local/sbin/mrpkg

cat > /usr/local/etc/moonrise/mfs.json <<EOF
{"dataset":"$DATASET","version":"1.0.2"}
EOF
if [ ! -f /usr/local/etc/moonrise/daemon.token ]; then
  openssl rand -hex 32 > /usr/local/etc/moonrise/daemon.token
fi
chmod 600 /usr/local/etc/moonrise/daemon.token

cat > /usr/local/etc/rc.d/moonrise <<'EOF'
#!/bin/sh
# PROVIDE: moonrise
# REQUIRE: NETWORKING
# KEYWORD: shutdown
. /etc/rc.subr
name="moonrise"
rcvar="moonrise_enable"
moonrise_enable=${moonrise_enable:-"NO"}
start_cmd="moonrise_start"
stop_cmd="moonrise_stop"

moonrise_start() {
  PYTHONPATH=/usr/local/lib/moonrise MFS_DAEMON_TOKEN=$(cat /usr/local/etc/moonrise/daemon.token) \
    /usr/local/bin/python3 -m moonrise_core.daemon >> /var/log/moonrise/daemon.log 2>&1 &
  echo $! > /var/run/moonrise-daemon.pid
  /usr/local/bin/python3 -m http.server 8080 --bind 127.0.0.1 --directory /usr/local/www/moonrise \
    >> /var/log/moonrise/web.log 2>&1 &
  echo $! > /var/run/moonrise-web.pid
}
moonrise_stop() {
  for pidfile in /var/run/moonrise-daemon.pid /var/run/moonrise-web.pid; do
    [ -f "$pidfile" ] && kill "$(cat "$pidfile")" 2>/dev/null || true
    rm -f "$pidfile"
  done
}
run_rc_command "$1"
EOF
chmod 755 /usr/local/etc/rc.d/moonrise

echo 'moonrise_enable="YES"' >> /etc/rc.conf
# Native bridge UI integration and a non-root Wayland/X session are deliberate handoff tasks.
# Do not auto-start Chromium as root in a final release image.
echo "Provision core files complete. Continue with HANDOFF_PROMPT.md UI/native-bridge tasks before image release."
