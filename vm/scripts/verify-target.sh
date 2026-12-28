#!/bin/sh
# Execute on a build host against a running disposable target VM over SSH.
set -eu
HOST=${SSH_HOST:-127.0.0.1}
PORT=${SSH_PORT:-10022}
USER=${SSH_USER:-freebsd}
KEY=${SSH_KEY:-}
SSH_OPTS="-o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -p $PORT"
[ -z "$KEY" ] || SSH_OPTS="$SSH_OPTS -i $KEY"
REPORT=${1:-verify-report.json}

# Remote verification is intentionally read-only: no compact --apply and no snapshot deletion.
ssh $SSH_OPTS "$USER@$HOST" '
  set -e
  echo "kernel=$(uname -s)"
  echo "release=$(freebsd-version)"
  echo "arch=$(uname -m)"
  zpool list -H -o name,size,alloc,free
  /usr/local/sbin/mfs status
  /usr/local/sbin/mfs verify
  test -f /usr/local/www/moonrise/index.html
  curl -fsS http://127.0.0.1:8765/v1/health
'
{
  printf '{\n  "ok": true,\n  "target": "%s:%s",\n  "mode": "read-only-remote-verification",\n  "verified_at_unix": %s\n}\n' "$HOST" "$PORT" "$(date +%s)"
} > "$REPORT"
echo "Wrote $REPORT"
