# Fresh Linux appliance deployment

Create a normal Ubuntu Server **24.04 LTS, amd64** VM on Proxmox. Use the one-command
public-repository installation below. Proxmox hosts the VM; the installer works
inside Ubuntu and needs no Proxmox API credential or access to another host.
The result is an HTTPS console with first-visit operator-account setup.

Start with 4 vCPU, 8 GiB RAM and a 32 GiB system disk, with at least 8 GiB free
in `/var/cache` for builds. Provision **512 GiB or larger staging storage** as a
starting point, sized for the source images and retained deltas. The console
checks actual free space against the selected source's logical disk size before
capture; a 256 GiB guest needs about 802 GiB free under its conservative budget.
See [task cleanup and storage sizing](task-management.md) for the formula and
cleanup controls. The installer does not partition, format or mount disks.
Enable the QEMU guest-agent option on the Proxmox VM if you want guest-agent
reporting; its Ubuntu package is installed automatically.

## One-command installation

On the fresh Ubuntu VM, paste this single command. It installs Git and CA
certificates, downloads the public repository's maintained branch into
`$HOME/hv2pve`, then runs the bootstrap. No fork, GitHub account or token is
needed. Start from a VM where `$HOME/hv2pve` does not already exist.

```bash
sudo apt-get update && sudo apt-get install -y ca-certificates git && git clone --depth 1 --branch harden-delta-cutover https://github.com/Jestel2/hv2pve.git "$HOME/hv2pve" && sudo bash "$HOME/hv2pve/install/bootstrap-console.sh"
```

The maintained console is on **`harden-delta-cutover`**; the historical default
`main` branch does not contain it. The command selects the maintained branch
explicitly. To install from an organization fork instead, substitute that
repository's URL and the branch containing the maintained appliance code.

The installer prompts once for the appliance DNS hostname or IPv4 address and
the browser/operator network CIDR. Prefer the setup workstation's `/32` during
commissioning. Any client allowed by this network can create the first account
until commissioning closes. There is no shared or default password.

For unattended VM configuration, supply those two non-secret values up front:

```bash
sudo bash "$HOME/hv2pve/install/bootstrap-console.sh" \
  --hostname hv2pve.example.org \
  --operator-network 192.0.2.42/32
```

These are example values, not a work network configuration. Optional
`--https-port` defaults to **8443**. The hostname must resolve to this VM on the
operator workstation. Allow the chosen TCP port through your VM/network firewall
from the selected operator network. The installer does not change UFW or upstream
firewalls. Backend port 8092 binds only to loopback.

The installer shows five phases: packages, source builds, HTTPS configuration,
service installation, and verified GUI readiness. It prints the URL only after
the HTTPS session endpoint is healthy. It builds committed source, ignores
untracked files and refuses tracked modifications. Keep your checkout clean.

## Browser handoff and certificates

Open the printed `https://HOSTNAME:8443/` URL. The default is a locally generated
certificate with the configured hostname/IP in its SAN. Verify the printed
SHA256 certificate fingerprint through your trusted VM console and arrange trust
on the operator workstation. A browser warning is expected until trusted.

For an organization-issued certificate, provide the PEM certificate/full chain
and matching **unencrypted** private-key paths on the VM at first installation:

```bash
sudo bash "$HOME/hv2pve/install/bootstrap-console.sh" \
  --hostname hv2pve.example.org --operator-network 192.0.2.42/32 \
  --tls-cert /secure-provisioning/fullchain.pem \
  --tls-key /secure-provisioning/server.key
```

Supply those files through your organization's secure provisioning mechanism.
They never belong in Git or chat. The unattended nginx service needs its
key on disk, protected in `/etc/hv2pve-console/tls` (directory 0700, key 0600).
The installer validates key matching, hostname/IP and expiry. It does not
configure certificate renewal; replace the certificate before it expires.

Create the operator account in the GUI, then configure the environment and
connections, install the displayed appliance public key on the selected hosts,
and verify their SSH fingerprints through a trusted administrative channel.
Select **direct Windows OpenSSH** for the Hyper-V source. The generated Windows
x64 helper travels from this appliance over verified SCP; it needs no access
to the home GitHub repository or release. Nested Proxmox guest-agent transport
is not supported for these bundled source tools and is rejected before source
changes. Existing legacy installations without bundles retain their old behavior.

Run connection testing, source-tool preparation and discovery from the GUI.
Installation itself does not connect to a hypervisor, import lab inventory,
start a migration or modify a source VM. The existing migration checkpoints
still apply after deployment.

## Reruns, updates and recovery

For an existing installation, use this update command when all jobs are idle.
It pulls the maintained branch and reruns the installer without cloning again:

```bash
git -C "$HOME/hv2pve" pull --ff-only && sudo bash "$HOME/hv2pve/install/bootstrap-console.sh"
```

The bootstrap remembers hostname, port and operator network, rebuilds
from the checked-out commit and preserves operator settings, SSH identity,
migration records and TLS material. Sign in again after the service restart.
Do not start jobs while updating. Running/queued jobs cause a refusal.

If bootstrap is interrupted after the clone succeeds, correct the reported
cause and retry only the installer:

```bash
sudo bash "$HOME/hv2pve/install/bootstrap-console.sh"
```

An ownership marker permits retrying an incomplete first installation. Existing
unmanaged installations are refused rather than adopted. Do not delete that
marker or operator state to force adoption. Failed activation restores the
previous managed release/proxy configuration where one exists; first-install
failure disables the console. Ubuntu package installations are not rolled back.

Paths:

| Purpose | Path |
| --- | --- |
| Immutable application releases | `/opt/hv2pve-console/releases/` |
| Current release | `/opt/hv2pve-console/current` |
| Runtime account, SSH and migration state | `/var/lib/hv2pve-console/` |
| Bootstrap endpoint/build receipt | `/etc/hv2pve-console/bootstrap.json` |
| HTTPS certificate and private key | `/etc/hv2pve-console/tls/` |
| nginx site | `/etc/nginx/conf.d/hv2pve-console.conf` |
| Console endpoint override | `/etc/systemd/system/hv2pve-console.service.d/bootstrap.conf` |

Back up runtime state using protected system backups while idle; do not commit
it to Git. Restrict access to those backups because they include the
appliance SSH identity and operator verifier. Review logs with
`sudo journalctl -u hv2pve-console -u nginx --no-pager`.

Endpoint changes and certificate rotation are deliberate administrative
operations, not installer flags on an existing appliance. While idle, stop
the console, back up its managed configuration using a protected system backup,
then change the nginx hostname/port/network, matching systemd `--public-origin`,
and matching `endpoint` fields in `bootstrap.json` together. For certificate
rotation, securely replace the matching pair with the same ownership/modes;
validate SAN, expiry and key match before activation. Run `sudo nginx -t`,
`sudo systemctl daemon-reload`, start the console and reload nginx. Verify HTTPS
and operator sign-in from the intended workstation. Restore the protected
configuration backup if verification fails. Never remove `operator.json`.

## Dependencies and validation boundary

Bootstrap installs Ubuntu packages and downloads pinned Node LTS, locked npm
packages and .NET/NuGet dependencies. npm and dotnet run as an unprivileged build
account in transient systemd jobs with private temporary filesystems. Corporate proxy, CA and package-repository policies must be configured
on the VM first; the installer does not bypass certificate validation. Fully
offline installation and ARM guests are not supported by this bootstrap.

The disposable Ubuntu CI job exercises real installation, HTTPS commissioning,
bundled-helper provenance and a second installation preserving account/settings/
certificate. It does not test your DNS, firewall, enterprise CA or Proxmox VM
hardware. Appliance deployment checks do not expand the guest migration
qualification in [guest-support.md](guest-support.md).
