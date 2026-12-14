# Task cancellation, cleanup and staging capacity

## Cancel remaining work

Open a migration and expand **Task management and cleanup**. Choose **Cancel
remaining work**. The UI acknowledges the request immediately and shows it
while the current operation finishes. A queued operation is cancelled before
dispatch. A guided run stops before starting its next stage.

Cancellation never kills a disk write, deletes a source checkpoint, undoes a
completed change or starts/stops either VM. For example, cancelling while an
isolated test is starting leaves that test VM running once startup completes.
Use the normal stage controls to stop it before cleanup. Cancelling during
source shutdown can leave the source off; inspect the retained state before
continuing or following rollback. The current operation can take time to finish.

Failed/interrupted operations with uncertain external effects still require
inspection and recovery. Cancellation cannot be used to erase that uncertainty.
After inspected recovery is explicitly resumed, its earlier cancellation request
is cleared. A cancelled run retains its completed stages and state; a new guided
run can adopt a supported existing phase, or the operator can use individual
stage controls. There is no automatic rollback.

Environment jobs have **Cancel after current operation** while running and
**Clear finished task** afterward. Clearing hides the task from the normal list
and retains its audit/idempotency record; repeating an old request does not
execute it again.

## Remove a migration and reclaim local files

1. Cancel an active/waiting run and wait for it to finish its current operation.
2. Resolve any interrupted work. Finish cutover/rollback or stop the isolated
   destination through its normal stage controls.
3. Choose **Review cleanup**. The preview lists the owned appliance folders,
   file count and allocated bytes that can be reclaimed.
4. Type the exact source name and choose **Remove migration and clean local
   files**.

The server rechecks the plan and blocks changed files, active work, incomplete
synchronization, unresolved recovery and an unfinished cutover. For an allocated
destination before completion, it verifies the exact destination is stopped on
the expected test network and the source is running. Closed migrations retain
their recorded outcome and do not require stopping the production destination.

Cleanup removes only that migration's files under the appliance's
`artifacts/<migration-id>` and its owned `jobs/<job-id>` receipt directories.
The controller record leaves the queue, and a compact report, full state and
cleanup receipt remain under `archives/migrations/<migration-id>`. Job metadata
remains archived for audit and duplicate-request protection.

**Remote VMs, disks, snapshots, Hyper-V exports/reference points and shared
helper downloads remain.** Their cleanup is a separate administrative operation.
Appliance credentials, environment settings and other migrations are untouched.
This is not a factory reset. Local captures cannot be restored by unarchiving;
create a new migration to start fresh, and select an unoccupied destination name.

If local file cleanup fails, the retained cleanup intent blocks further
execution for that migration. Use **Review cleanup** again and retry the same
cleanup; it never recaptures data. Symlinks, hardlinks, special files and mounted
subfolders are refused. The preview reports allocated local file bytes; storage
snapshots or underlying thin-provisioned storage may retain physical blocks.

## Storage sizing

The console shows appliance capacity on **Infrastructure** and migration-specific
space requirements in the migration details and preflight. Use **512 GiB or
larger for staging** as a starting recommendation, separate from the small OS/build
disk. A fixed 256 GiB or 512 GiB minimum cannot establish whether a particular
VM will fit.

Before a new baseline the conservative local budget is:

`3 × total logical source disk size + 10% of source size + 8 GiB`

This allows the baseline, two worst-case full-disk deltas, metadata and headroom.
Before each later synchronization the additional budget is one full logical disk
plus 10% and 8 GiB. Existing captures count against observed free space. Queued
and running jobs reserve their budgets against other new submissions. Each
transfer also checks its known file length and leaves a 2 GiB local reserve.
Unknown logical disk sizes block capture until source discovery is refreshed.

A 64 GiB guest therefore needs about **206.4 GiB free** initially. A 256 GiB
guest needs about **801.6 GiB free**; choose a 1 TiB or larger staging volume for
that case. Actual changed-range payloads may be much smaller, but repeated
cycles accumulate until the migration is cleaned up. These are local capacity
checks, not a filesystem quota or proof of free space on Hyper-V/Proxmox.

Size the filesystem containing `/var/lib/hv2pve-console` accordingly. The
installer does not format/mount/expand disks; provision that filesystem before
installation or perform a planned, backed-up migration of existing appliance
state while the service is stopped. Do not place arbitrary mounted subtrees in
individual migration artifact folders.

## Environment-neutral interface

New appliances start with empty environment/inventory/state. The operational
GUI no longer links to the former personal lab receipt. The optional `?demo=1`
preview contains synthetic example names, domains and verification values with
a visible demonstration label. Explicitly imported receipts and saved environment
values still show the operator's own data; upgrades do not erase those settings.
