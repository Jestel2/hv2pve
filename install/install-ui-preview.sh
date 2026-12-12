#!/usr/bin/env bash
# Install only the prebuilt read-only preview. The migration controller and
# credentials are outside this service's authority. Run from the repo root.
set -euo pipefail
test "$(id -u)" -eq 0 || { echo 'Run as root on the Linux appliance.' >&2; exit 1; }
UI_ROOT="${HV2PVE_UI_ROOT:-/opt/hv2pve-ui}"
UI_BIND="${HV2PVE_UI_BIND:-127.0.0.1}"
UI_PORT="${HV2PVE_UI_PORT:-8090}"
test -f ui/dist/index.html
test -f controller/ui_server.py
command -v python3 >/dev/null
UI_RELEASE=$(sha256sum ui/dist/index.html | cut -c1-16)
UI_DEST="$UI_ROOT/releases/$UI_RELEASE"
install -d -m 0755 "$UI_DEST/ui/dist" "$UI_DEST/controller" /etc/hv2pve-ui
install -m 0644 ui/dist/index.html "$UI_DEST/ui/dist/index.html"
install -m 0644 controller/ui_server.py "$UI_DEST/controller/ui_server.py"
install -m 0644 controller/guests.py "$UI_DEST/controller/guests.py"
install -m 0644 controller/state.py "$UI_DEST/controller/state.py"
install -m 0644 controller/workspace.py "$UI_DEST/controller/workspace.py"
if [ "${HV2PVE_UI_DEMO_RECEIPT:-0}" = 1 ]; then
  install -m 0644 ui/src/demo.json /etc/hv2pve-ui/receipt.json
fi
ln -sfn "$UI_DEST" "$UI_ROOT/current"
# All endpoint placement is runtime configuration. No credential is required.
if [ ! -e /etc/hv2pve-ui/runtime.env ]; then
  printf 'HV2PVE_UI_BIND=%s\nHV2PVE_UI_PORT=%s\n' "$UI_BIND" "$UI_PORT" > /etc/hv2pve-ui/runtime.env
  if [ "${HV2PVE_UI_DEMO_RECEIPT:-0}" = 1 ]; then
    printf 'HV2PVE_UI_RECEIPT=/etc/hv2pve-ui/receipt.json\n' >> /etc/hv2pve-ui/runtime.env
  fi
fi
cat > /etc/systemd/system/hv2pve-ui.service <<UNIT
[Unit]
Description=HV2PVE read-only UI preview
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
DynamicUser=yes
StateDirectory=hv2pve-ui
EnvironmentFile=/etc/hv2pve-ui/runtime.env
ExecStart=/usr/bin/python3 $UI_ROOT/current/controller/ui_server.py --bind \${HV2PVE_UI_BIND} --port \${HV2PVE_UI_PORT} --static-dir $UI_ROOT/current/ui/dist
Restart=on-failure
RestartSec=3
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
CapabilityBoundingSet=

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now hv2pve-ui.service
systemctl restart hv2pve-ui.service
systemctl is-active hv2pve-ui.service
printf 'UI preview configured on %s:%s (runtime.env is authoritative).\n' "$UI_BIND" "$UI_PORT"
