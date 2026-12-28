#!/bin/sh
# Moonrise 1.0.2 FreeBSD 15.2 ARM64 target provisioning (Phase 3 + Phase 4).
# Run INSIDE a disposable FreeBSD guest VM as root with MOONRISE_PROVISION=YES.
# Never runs on macOS. Verified against real guest dry-run package resolution.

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

zfs list "$POOL" >/dev/null 2>&1 || { echo "Pool $POOL not found; requires ZFS VM image." >&2; exit 5; }
mkdir -p /usr/local/mfs-data
if ! zfs list "$DATASET" >/dev/null 2>&1; then
  zfs create -o mountpoint=/usr/local/mfs-data "$DATASET"
fi
zfs mount "$DATASET" 2>/dev/null || true

echo "=== pkg update and dry-run package name verification ==="
pkg update -f

DRYOK=0
try_pkg() {
  if pkg install -n -y "$1" >/tmp/pkg-dry.log 2>&1; then
    return 0
  fi
  echo "dry-run failed for package '$1':"
  tail -n 8 /tmp/pkg-dry.log || true
  return 1
}

# Resolve core packages with dry-run first (never guess blindly on a new FreeBSD release).
CORE_PKGS=""
for p in python3 xorg-server xinit xterm openbox chromium curl; do
  if try_pkg "$p"; then
    CORE_PKGS="$CORE_PKGS $p"
  else
    echo "Required package '$p' did not pass dry-run resolution." >&2
    exit 10
  fi
done

INPUT_PKG=""
for p in xf86-input-libinput xf86-input-evdev; do
  if try_pkg "$p"; then INPUT_PKG=$p; break; fi
done

FONT_PKG=""
for p in wqy-microhei font-wqy-microhei noto-sans-cjk; do
  if try_pkg "$p"; then FONT_PKG=$p; break; fi
done

XRANDR_PKG=""
if try_pkg xrandr; then XRANDR_PKG=xrandr; fi
MESA_PKG=""
if try_pkg mesa-dri; then MESA_PKG=mesa-dri; fi

ALL_PKGS="$CORE_PKGS $INPUT_PKG $FONT_PKG $XRANDR_PKG $MESA_PKG"
echo "Resolved package set:$ALL_PKGS"
echo "Font package selected: ${FONT_PKG:-(none available)}"
START_PKG=$(date +%s)
# shellcheck disable=SC2086
pkg install -y $ALL_PKGS
END_PKG=$(date +%s)
echo "pkg install total seconds: $((END_PKG - START_PKG))"
pkg info python3 xorg-server openbox chromium | grep -E '^Name|^Version' || pkg info python3 openbox chromium

mkdir -p /usr/local/lib/moonrise /usr/local/www/moonrise /usr/local/etc/moonrise /var/db/moonrise /var/log/moonrise
rm -rf /usr/local/lib/moonrise/moonrise_core
cp -R "$ROOT/native/moonrise_core" /usr/local/lib/moonrise/
find /usr/local/lib/moonrise -name '__pycache__' -type d -exec rm -rf {} + 2>/dev/null || true
# Prefer Vite-built standalone offline HTML (already inlined by CI); fallback to release file in tree.
if [ -f "$ROOT/release/Moonrise-1.0.2-雙擊可用.html" ]; then
  cp "$ROOT/release/Moonrise-1.0.2-雙擊可用.html" /usr/local/www/moonrise/index.html
else
  echo "Missing release/Moonrise-1.0.2-雙擊可用.html" >&2
  exit 11
fi

cat > /usr/local/sbin/mfs <<'EOF'
#!/bin/sh
PYTHONPATH=/usr/local/lib/moonrise exec /usr/local/bin/python3 -c 'import sys; from moonrise_core.cli import mfs_main; sys.exit(mfs_main())' "$@"
EOF
cat > /usr/local/sbin/mrpkg <<'EOF'
#!/bin/sh
PYTHONPATH=/usr/local/lib/moonrise exec /usr/local/bin/python3 -c 'import sys; from moonrise_core.cli import mrpkg_main; sys.exit(mrpkg_main())' "$@"
EOF
chmod 755 /usr/local/sbin/mfs /usr/local/sbin/mrpkg

# Non-root desktop user 'moonrise' (not in wheel -> cannot su to root).
if ! pw user show moonrise >/dev/null 2>&1; then
  pw useradd moonrise -u 1001 -d /home/moonrise -m -s /bin/sh -c "Moonrise Desktop User"
fi
printf 'moonrise\n' | pw usermod moonrise -h 0
pw group show video >/dev/null 2>&1 && pw groupmod video -m moonrise || true
chown -R moonrise:moonrise /home/moonrise

# Daemon token: owned by root:moonrise 0640; webhost (moonrise) can read it for local config injection,
# other users cannot. Token is rotated on every service start by rc script.
if [ ! -f /usr/local/etc/moonrise/daemon.token ]; then
  /usr/local/bin/python3 -c 'import secrets; print(secrets.token_hex(32))' > /usr/local/etc/moonrise/daemon.token
fi
chown root:moonrise /usr/local/etc/moonrise/daemon.token
chmod 0640 /usr/local/etc/moonrise/daemon.token
printf '{"dataset":"%s","version":"1.0.2"}\n' "$DATASET" > /usr/local/etc/moonrise/mfs.json

# Desktop session scripts (run as moonrise, never root).
cat > /home/moonrise/.xinitrc <<'EOF'
#!/bin/sh
export HOME=/home/moonrise
export LANG=en_US.UTF-8
export LC_ALL=en_US.UTF-8
export DISPLAY=${DISPLAY:-:0}
export XDG_CACHE_HOME=/home/moonrise/.cache
mkdir -p "$HOME/.cache" "$HOME/.config"
if command -v xrandr >/dev/null 2>&1; then
  xrandr -s 1280x800 2>/dev/null || true
fi
if command -v xsetroot >/dev/null 2>&1; then
  xsetroot -solid '#132d38' || true
fi
WM=openbox
command -v openbox >/dev/null 2>&1 || WM=twm
$WM >> "$HOME/openbox.log" 2>&1 &
sleep 2
while true; do
  chromium --no-sandbox --disable-dev-shm-usage --disable-gpu \
    --no-first-run --no-default-browser-check --disable-background-networking \
    --disable-component-update --disable-sync --disable-extensions \
    --remote-debugging-address=127.0.0.1 --remote-debugging-port=9222 \
    --user-data-dir=/home/moonrise/.config/chromium-moonrise \
    --window-position=0,0 --window-size=1280,800 --start-maximized \
    http://127.0.0.1:8080/ >> /home/moonrise/chromium.log 2>&1 || true
  sleep 3
done
EOF
cp /home/moonrise/.xinitrc /home/moonrise/.xsession
chown moonrise:moonrise /home/moonrise/.xinitrc /home/moonrise/.xsession
chmod 755 /home/moonrise/.xinitrc /home/moonrise/.xsession

cat > /home/moonrise/.profile <<'EOF'
export LANG=en_US.UTF-8
export LC_ALL=en_US.UTF-8
EOF
chown moonrise:moonrise /home/moonrise/.profile

# Allow non-root Xorg to access virtio DRM and input nodes (applied at runtime in moonrise_desktop start).
grep -q '^own /dev/dri/card0' /etc/devfs.conf 2>/dev/null || cat >> /etc/devfs.conf <<'EOF'
own /dev/dri/card0 moonrise:moonrise
own /dev/input/event0 moonrise:moonrise
EOF

# Supervised rc service for daemon + local web host.
cat > /usr/local/etc/rc.d/moonrise <<'EOF'
#!/bin/sh
# PROVIDE: moonrise
# REQUIRE: NETWORKING zfs
# BEFORE: LOGIN
# KEYWORD: shutdown

. /etc/rc.subr
name="moonrise"
rcvar="moonrise_enable"
load_rc_config $name
: ${moonrise_enable:=NO}
start_cmd="moonrise_start"
stop_cmd="moonrise_stop"
status_cmd="moonrise_status"
extra_commands="restart"

moonrise_start() {
  mkdir -p /var/log/moonrise /var/db/moonrise
  /usr/local/bin/python3 -c 'import secrets; print(secrets.token_hex(32))' > /usr/local/etc/moonrise/daemon.token
  chown root:moonrise /usr/local/etc/moonrise/daemon.token
  chmod 0640 /usr/local/etc/moonrise/daemon.token

  env PYTHONPATH=/usr/local/lib/moonrise /usr/local/bin/python3 -m moonrise_core.supervisor --daemonize \
    --child-pidfile /var/run/moonrise-daemon.pid --supervisor-pidfile /var/run/moonrise-daemon-sup.pid \
    --log /var/log/moonrise/daemon.log --restart-delay 1 -- \
    /usr/bin/env PYTHONPATH=/usr/local/lib/moonrise MFS_DAEMON_TOKEN_FILE=/usr/local/etc/moonrise/daemon.token \
    MFS_DATASET=zroot/moonrise MFS_REGISTRY=/var/db/moonrise/mfs-registry.json \
    MFS_DAEMON_ALLOW_COMPACT=NO MFS_DAEMON_MAINTENANCE_INTERVAL=5 MOONRISE_TERMINAL_USER=moonrise \
    /usr/local/bin/python3 -m moonrise_core.daemon

  env PYTHONPATH=/usr/local/lib/moonrise /usr/local/bin/python3 -m moonrise_core.supervisor --daemonize --user moonrise \
    --child-pidfile /var/run/moonrise-web.pid --supervisor-pidfile /var/run/moonrise-web-sup.pid \
    --log /var/log/moonrise/web.log --restart-delay 1 -- \
    /usr/bin/env PYTHONPATH=/usr/local/lib/moonrise MOONRISE_WEB_ROOT=/usr/local/www/moonrise \
    MFS_DAEMON_TOKEN_FILE=/usr/local/etc/moonrise/daemon.token MFS_DATASET=zroot/moonrise \
    /usr/local/bin/python3 -m moonrise_core.webhost

  i=0
  while [ "$i" -lt 30 ]; do
    if curl -fsS http://127.0.0.1:8765/v1/health >/dev/null 2>&1 && curl -fsS http://127.0.0.1:8080/ >/dev/null 2>&1; then
      echo "moonrise daemon and local web host ready."
      return 0
    fi
    sleep 1
    i=$((i + 1))
  done
  echo "moonrise services failed health check after start" >&2
  tail -n 20 /var/log/moonrise/daemon.log /var/log/moonrise/web.log >&2 || true
  return 1
}

moonrise_stop() {
  for sfile in /var/run/moonrise-daemon-sup.pid /var/run/moonrise-web-sup.pid; do
    if [ -f "$sfile" ]; then
      kill -TERM "$(cat "$sfile")" 2>/dev/null || true
    fi
  done
  i=0
  while [ "$i" -lt 15 ]; do
    alive=0
    for sfile in /var/run/moonrise-daemon-sup.pid /var/run/moonrise-web-sup.pid; do
      if [ -f "$sfile" ] && kill -0 "$(cat "$sfile")" 2>/dev/null; then alive=1; fi
    done
    [ "$alive" -eq 0 ] && break
    sleep 1
    i=$((i + 1))
  done
  for pfile in /var/run/moonrise-daemon.pid /var/run/moonrise-web.pid; do
    if [ -f "$pfile" ]; then kill -KILL "$(cat "$pfile")" 2>/dev/null || true; rm -f "$pfile"; fi
  done
  rm -f /var/run/moonrise-daemon-sup.pid /var/run/moonrise-web-sup.pid
}

moonrise_status() {
  if [ -f /var/run/moonrise-daemon.pid ] && kill -0 "$(cat /var/run/moonrise-daemon.pid)" 2>/dev/null; then
    echo "moonrise daemon running (pid $(cat /var/run/moonrise-daemon.pid)), web pid $(cat /var/run/moonrise-web.pid 2>/dev/null || echo none)"
    return 0
  fi
  echo "moonrise not running"
  return 1
}

run_rc_command "$1"
EOF
chmod 755 /usr/local/etc/rc.d/moonrise

# Supervised non-root graphical session on ttyv0 (X session + openbox + chromium run as moonrise).
cat > /usr/local/etc/rc.d/moonrise_desktop <<'EOF'
#!/bin/sh
# PROVIDE: moonrise_desktop
# REQUIRE: moonrise
# BEFORE: LOGIN
# KEYWORD: shutdown

. /etc/rc.subr
name="moonrise_desktop"
rcvar="moonrise_desktop_enable"
load_rc_config $name
: ${moonrise_desktop_enable:=NO}
start_cmd="moonrise_desktop_start"
stop_cmd="moonrise_desktop_stop"
status_cmd="moonrise_desktop_status"

moonrise_desktop_start() {
  # Release ttyv0 from getty so X owns the graphical console cleanly (serial ttyu0 untouched).
  sed -i '' -E '/^ttyv0[[:space:]]/ s/[[:space:]]on([[:space:]]|$)/ off/' /etc/ttys
  kill -HUP 1 2>/dev/null || true
  mkdir -p /tmp/.X11-unix /var/log/moonrise && chmod 1777 /tmp/.X11-unix
  for node in /dev/dri/card0 /dev/dri/renderD128 /dev/input/event* /dev/ttyv1; do
    [ -e "$node" ] && chown moonrise:moonrise "$node" 2>/dev/null || true
  done
  env PYTHONPATH=/usr/local/lib/moonrise /usr/local/bin/python3 -m moonrise_core.supervisor --daemonize --user moonrise \
    --child-pidfile /var/run/moonrise-x.pid --supervisor-pidfile /var/run/moonrise-x-sup.pid \
    --log /var/log/moonrise/session.log --restart-delay 3 -- \
    /usr/local/bin/xinit /home/moonrise/.xinitrc -- :0 vt1 -nolisten tcp -keeptty
  echo "moonrise_desktop session supervisor started."
}

moonrise_desktop_stop() {
  if [ -f /var/run/moonrise-x-sup.pid ]; then
    kill -TERM "$(cat /var/run/moonrise-x-sup.pid)" 2>/dev/null || true
  fi
  sleep 2
  if [ -f /var/run/moonrise-x.pid ]; then
    kill -KILL "$(cat /var/run/moonrise-x.pid)" 2>/dev/null || true
    rm -f /var/run/moonrise-x.pid
  fi
  rm -f /var/run/moonrise-x-sup.pid
}

moonrise_desktop_status() {
  if [ -f /var/run/moonrise-x.pid ] && kill -0 "$(cat /var/run/moonrise-x.pid)" 2>/dev/null; then
    echo "moonrise_desktop running (pid $(cat /var/run/moonrise-x.pid))"
    return 0
  fi
  echo "moonrise_desktop not running"
  return 1
}

run_rc_command "$1"
EOF
chmod 755 /usr/local/etc/rc.d/moonrise_desktop

# Persist rc.conf settings idempotently.
sysrc moonrise_enable="YES"
sysrc moonrise_desktop_enable="YES"
sysrc dbus_enable="YES"
sysrc sshd_enable="YES"
sed -i '' 's/^[#[:space:]]*PermitRootLogin.*/PermitRootLogin no/' /etc/ssh/sshd_config || true
grep -q '^PermitRootLogin' /etc/ssh/sshd_config || echo 'PermitRootLogin no' >> /etc/ssh/sshd_config
sed -i '' 's/^[#[:space:]]*PasswordAuthentication.*/PasswordAuthentication yes/' /etc/ssh/sshd_config || true
mkdir -p /etc/ssh/sshd_config.d
printf 'PermitRootLogin no\n' > /etc/ssh/sshd_config.d/00-moonrise-hardening.conf
/usr/sbin/sshd -t
/usr/sbin/sshd -T > /var/log/moonrise/sshd-effective-config.txt 2>&1 || true
echo "Effective sshd PermitRootLogin lines: $(grep -i 'permitroot' /var/log/moonrise/sshd-effective-config.txt || true)"
grep -q '^Include .*sshd_config.d' /etc/ssh/sshd_config || sed -i '' '1i\
Include /etc/ssh/sshd_config.d/*
' /etc/ssh/sshd_config
service sshd restart || service sshd start

# Ensure Python modules import cleanly from installed location and HTTP compact is policy-locked.
PYTHONPATH=/usr/local/lib/moonrise MFS_DATASET="$DATASET" python3 -c 'import moonrise_core.daemon, moonrise_core.webhost, moonrise_core.supervisor, moonrise_core.mfs; print("native modules import OK")'
/usr/local/sbin/mfs --dataset "$DATASET" verify

echo "Provision complete (native-zfs daemon + supervised web + non-root moonrise session). Starting services..."
service moonrise start
service moonrise status
service moonrise_desktop start
sleep 2
service moonrise_desktop status
