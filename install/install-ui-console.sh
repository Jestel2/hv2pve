#!/usr/bin/env bash
# Install the authenticated HV2PVE console as a separate loopback-only service.
# The legacy read-only preview and migration engine installation are untouched.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

if [ "$(id -u)" -ne 0 ]; then
  echo 'Run this installer as root on the Linux appliance.' >&2
  exit 1
fi

CONSOLE_PORT="${HV2PVE_CONSOLE_PORT:-8092}"
if [[ ! "$CONSOLE_PORT" =~ ^[0-9]{1,5}$ ]] || (( CONSOLE_PORT < 1024 || CONSOLE_PORT > 65535 )); then
  echo 'HV2PVE_CONSOLE_PORT must be an unprivileged TCP port from 1024 to 65535.' >&2
  exit 1
fi

for path in ui/dist/index.html controller/console_server.py controller/console_ops.py \
            controller/connections.py controller/console_auth.py controller/hv2pve.py \
            hyperv/scripts/export-inventory.ps1; do
  test -f "$path" || { echo "Required console file is missing: $path" >&2; exit 1; }
done
for command in python3 rsync ssh ssh-keygen systemctl; do
  command -v "$command" >/dev/null || { echo "Required command is missing: $command" >&2; exit 1; }
done

CONSOLE_USER=hv2pve-console
CONSOLE_GROUP=hv2pve-console
CONSOLE_ROOT=/opt/hv2pve-console
STATE_DIR=/var/lib/hv2pve-console
SERVICE=/etc/systemd/system/hv2pve-console.service

if ! getent group "$CONSOLE_GROUP" >/dev/null; then
  groupadd --system "$CONSOLE_GROUP"
fi
if ! getent passwd "$CONSOLE_USER" >/dev/null; then
  useradd --system --gid "$CONSOLE_GROUP" --home-dir "$STATE_DIR" \
    --shell /usr/sbin/nologin --no-create-home "$CONSOLE_USER"
fi

RELEASE_ID="$({ find controller hyperv ui/dist -type f \
  ! -path '*/__pycache__/*' ! -name '*.pyc' -print0 | sort -z | xargs -0 sha256sum; } | sha256sum | cut -c1-20)"
RELEASE="$CONSOLE_ROOT/releases/$RELEASE_ID"
install -d -m 0755 "$RELEASE/controller" "$RELEASE/hyperv" "$RELEASE/ui/dist" \
  "$CONSOLE_ROOT/releases" "$STATE_DIR"
rsync -a --delete --exclude '__pycache__/' --exclude '*.pyc' controller/ "$RELEASE/controller/"
rsync -a --delete --exclude '__pycache__/' --exclude '*.pyc' hyperv/ "$RELEASE/hyperv/"
install -m 0644 ui/dist/index.html "$RELEASE/ui/dist/index.html"
chown -R root:root "$RELEASE"
chmod -R go-w "$RELEASE"
ln -sfn "$RELEASE" "$CONSOLE_ROOT/current"
chown "$CONSOLE_USER:$CONSOLE_GROUP" "$STATE_DIR"
chmod 0750 "$STATE_DIR"

cat > "$SERVICE" <<UNIT
[Unit]
Description=HV2PVE authenticated migration console
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$CONSOLE_USER
Group=$CONSOLE_GROUP
UMask=0077
StateDirectory=hv2pve-console
StateDirectoryMode=0750
WorkingDirectory=$CONSOLE_ROOT/current
ExecStart=/usr/bin/python3 $CONSOLE_ROOT/current/controller/console_server.py --bind 127.0.0.1 --port $CONSOLE_PORT --workspace-dir $STATE_DIR --public-origin http://127.0.0.1:$CONSOLE_PORT --commission
Restart=on-failure
RestartSec=3
TimeoutStopSec=1d
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
CapabilityBoundingSet=

[Install]
WantedBy=multi-user.target
UNIT
chmod 0644 "$SERVICE"

systemctl daemon-reload
systemctl enable hv2pve-console.service >/dev/null
if systemctl is-active --quiet hv2pve-console.service; then
  systemctl restart hv2pve-console.service
else
  systemctl start hv2pve-console.service
fi
systemctl is-active --quiet hv2pve-console.service

printf 'Installed authenticated console release %s.\n' "$RELEASE_ID"
printf 'Listener: 127.0.0.1:%s (loopback only; use an SSH local tunnel).\n' "$CONSOLE_PORT"
printf 'First visit enables one-time operator account setup. Keep %s/operator.json intact.\n' "$STATE_DIR"
