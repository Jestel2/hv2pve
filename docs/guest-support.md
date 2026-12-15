# Guest compatibility targets

Windows Server, Windows 11, Rocky Linux and AlmaLinux have explicit preparation
profiles in `controller/guests.py`. Rocky9.9 and Alma9.9 passed full isolated
baseline/native-sync/final-sync/cutover/rollback rehearsals on2026-12-13; Alma
used the maintained controller with full-disk verification and pristine snapshots.
These single-disk synthetic workloads do not qualify production application roles,
other releases or multi-disk guests. Windows Server2022 completed an isolated
Audit Mode rehearsal of transfer/sync/boot/rollback mechanics. A separate normal
Windows Server 2022 rehearsal completed on 2026-12-14: ordinary source and
destination sign-in, preserved identity, signed-driver preparation, full 64-GiB
native/final-sync verification, synthetic workload checks, isolated cutover and
rollback. This was single-disk, crash-consistent lab evidence with manual driver
preparation, not general production qualification. Windows11 remains pending.
Editions, releases and application roles must be recorded for every qualification.

## Windows acceptance is normal installed state

Audit Mode is a disposable test-harness state, not an acceptable Windows
migration result. A qualifying Windows rehearsal must start with a source that
has completed setup and reaches its ordinary sign-in and workload state; the
isolated destination must reach that same state and pass application/data
checks. Keep the source disk state intact: the current seed path copies the
guest disk and changes destination virtual hardware, but does not run Sysprep,
reset OOBE, or change Audit Mode. Therefore an Audit Mode source will remain in
Audit Mode after migration. The existing Windows Server Audit Mode rehearsal
proves transfer/sync/boot mechanics for that fixture only; it does not qualify
normal Windows migration.

The operator workflow should make source, destination storage/network, and
transfer straightforward, while retaining explicit baseline, isolated boot,
sync, application verification, and authorized cutover gates. The staged console now exposes separate source shutdown, final sync,
destination activation, validation, rollback and closure actions. Production
scope remains blocked for unqualified profiles. This implementation has local
backend/browser coverage but is not yet deployed or live-rehearsed end to end;
see [workspace workflow and limits](workspace.md).

The CLI exposes read-only profiles and preparation plans:

```bash
python3 controller/hv2pve.py guest-profiles
python3 controller/hv2pve.py guest-plan --profile windows-11 --state /path/to/state.json
```

Seed selects a profile with `--guest-profile windows-server`, `windows-11`,
`rocky-linux` or `alma-linux`. Missing preparation confirmations block before any
Proxmox allocation. Use repeated `--confirm-guest-check CHECK` only after the
corresponding preparation is verified. These are attestations, not automatic driver,
encryption or role checks. `guest-plan` lists required checks and blockers. Never
pass a password or recovery key through these flags.

Windows profiles start with SATA/E1000 to minimize the need for new drivers. Verify
the actual clone's boot drivers or perform offline conversion before acknowledging
`boot-drivers`; AHCI/E1000 availability is not guaranteed. Windows Server additionally
requires role-aware isolated testing for AD DS, clustering, RDS and applications.

Windows 11 requires known Generation 2 hardware, at least 2 vCPUs, 4 GiB startup
RAM and a 64 GiB OS disk. Seeding allocates a new TPM 2.0 state volume on the
chosen destination storage. A new TPM does not migrate sealed keys; verify BitLocker
recovery through a managed secret path, CPU support and signed Secure Boot before
testing. No firmware/TPM/license requirement is bypassed. TPM volume support and
actual Windows boot remain unqualified until the rehearsal.

Rocky/Alma use VirtIO SCSI/network after `boot-drivers` preparation: inspect/rebuild
the working clone's initramfs using dracut for virtio_pci, virtio_scsi and virtio_net.
`linux-boot` verifies GRUB/UEFI, UUID/LVM mounts, signed modules/Secure Boot and SELinux.
`network-mapping` verifies NetworkManager connections using the preserved MAC rather
than an obsolete Hyper-V interface name. Existing source disks are never edited by
the profile planner. Linux offline conversion and driver preparation are not automated yet. The
Windows console offers narrowly scoped fixed-RAM/media preparation, guest
inspection and signed QEMU firmware-device driver installation; ordinary
sign-in, source identity comparison and application checks remain manual.

Profile-seeded destinations record `guest_qualification: unqualified`; the production
authorization gate rejects them even if isolated boot and sync flags are later set.
Profile metadata must stay in the migration state. Generic legacy `--guest-os`
behavior is unchanged and does not qualify these requested profiles. No caller should
use it to bypass profile preparation or assert support.

Automatic libguestfs inspection recognizes the four requested profiles when it
can identify a single OS root and selects their preparation gates. Unknown or
ambiguous inspection stays unknown rather than guessing a distro or edition.

Qualification requires a disposable source for each OS/release with real capture,
seed, driver/firmware/network boot, application checks, online sync, replay/recovery,
and controlled cutover/rollback evidence. Current limits for multi-disk guests,
transport interruptions and controller ownership/locking still apply.
