[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$FrozenDiskPath,
    [Parameter(Mandatory)][string]$RctId,
    [Parameter(Mandatory)][string]$MigrationId,
    [Parameter(Mandatory)][string]$DiskId,
    [Parameter(Mandatory)][uint64]$Sequence,
    [Parameter(Mandatory)][string]$ReferenceFrom,
    [Parameter(Mandatory)][string]$ReferenceTo,
    [Parameter(Mandatory)][string]$OutputDirectory,
    [string]$RecoverySnapshotInstanceID = $ReferenceTo,
    [string]$RctExecutable = (Join-Path $PSScriptRoot '..\..\native\Hv2Pve.Rct\bin\Release\net8.0-windows\Hv2Pve.Rct.exe')
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
Import-Module Hyper-V -ErrorAction Stop
$namespace = 'root/virtualization/v2'

function Get-RecoverySnapshot {
    # The caller owns creation/conversion. Capture owns its temporary read-only
    # attachment and files; never resolve by name or substitute the active disk.
    $escaped = $RecoverySnapshotInstanceID.Replace("'", "''")
    $items = @(Get-CimInstance -Namespace $namespace -ClassName Msvm_VirtualSystemSettingData -Filter "InstanceID='$escaped'")
    if ($items.Count -ne 1 -or $items[0].VirtualSystemType -ne 'Microsoft:Hyper-V:Snapshot:Recovery') {
        throw 'Native capture requires the exact existing recovery checkpoint, before conversion.'
    }
    return $items[0]
}

function Get-NativeInfo {
    $text = @(& $RctExecutable info --disk $FrozenDiskPath)
    if ($LASTEXITCODE -ne 0) { throw 'Native frozen-disk inspection failed.' }
    return ($text -join [Environment]::NewLine) | ConvertFrom-Json
}

if (-not (Test-Path -LiteralPath $RctExecutable)) { throw "RCT executable not found: $RctExecutable" }
if (-not (Test-Path -LiteralPath $FrozenDiskPath)) { throw "Frozen disk not found: $FrozenDiskPath" }
if ($ReferenceTo -ne $RecoverySnapshotInstanceID) { throw 'ReferenceTo must identify the recovery checkpoint being captured.' }
if (Test-Path -LiteralPath $OutputDirectory) { throw 'Capture output directory already exists; inspect the prior attempt before retrying.' }

$snapshot = Get-RecoverySnapshot
# Emit a canonical GUID so Windows provider casing does not cause a false
# identity mismatch when the receipt is consumed by Linux/JSON tooling.
$vmId = ([guid]$snapshot.VirtualSystemIdentifier).ToString('D')
$escapedBase = $ReferenceFrom.Replace("'", "''")
$base = @(Get-CimInstance -Namespace $namespace -ClassName Msvm_VirtualSystemReferencePoint -Filter "InstanceID='$escapedBase'")
if ($base.Count -ne 1 -or $base[0].VirtualSystemIdentifier -ne $vmId -or $base[0].ReferencePointType -ne 2) {
    throw 'Native capture base must be an RCT reference point for the checkpoint VM.'
}

# Single-disk support is explicit: never assign a caller's ID to another ordinal.
$disks = @(Get-CimAssociatedInstance -InputObject $snapshot -ResultClassName Msvm_StorageAllocationSettingData |
    Where-Object { $_.ResourceSubType -eq 'Microsoft:Hyper-V:Virtual Hard Disk' })
if ($disks.Count -ne 1 -or @($disks[0].HostResource).Count -ne 1 -or
    @($base[0].ResilientChangeTrackingIdentifiers).Count -ne 1 -or
    [string]$base[0].ResilientChangeTrackingIdentifiers[0] -ne $RctId) {
    throw 'Native capture requires an unambiguous single-disk checkpoint and its exact base RCT ID.'
}
$FrozenDiskPath = (Resolve-Path -LiteralPath $FrozenDiskPath).ProviderPath
$expectedPath = (Resolve-Path -LiteralPath ([string]$disks[0].HostResource[0])).ProviderPath
if ($FrozenDiskPath -ne $expectedPath) { throw 'FrozenDiskPath is not the disk view associated with this recovery checkpoint.' }
$vm = Get-VM -Id ([guid]$vmId) -ErrorAction Stop
$activePaths = @(Get-VMHardDiskDrive -VM $vm | ForEach-Object { (Resolve-Path -LiteralPath $_.Path).ProviderPath })
if ($FrozenDiskPath -in $activePaths) { throw 'Native capture cannot read the active writable VM disk.' }

$before = Get-NativeInfo
if (-not $before.rct_enabled -or $before.newer_changes -or -not $before.most_recent_rct_id) {
    throw 'Checkpoint disk is not an unchanged sealed RCT view.'
}
$targetRctId = [string]$before.most_recent_rct_id
$virtualSize = [uint64]$before.virtual_size

New-Item -ItemType Directory -Path $OutputDirectory -ErrorAction Stop | Out-Null
$work = Join-Path $OutputDirectory '.capture'
New-Item -ItemType Directory -Path $work -ErrorAction Stop | Out-Null
$ranges = Join-Path $work 'ranges.json'
$payload = Join-Path $work 'delta.bin'
$metadata = Join-Path $work 'delta.json'
& $RctExecutable query --disk $FrozenDiskPath --rct-id $RctId --output $ranges | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Native RCT range query failed; incomplete capture files remain in .capture.' }
$rangeData = Get-Content -LiteralPath $ranges -Raw | ConvertFrom-Json
if ([uint64]$rangeData.virtual_size -ne $virtualSize -or $rangeData.rct_id -ne $RctId) {
    throw 'Native range query does not match the attested disk size/base ID.'
}

$attached = $false
$captureError = $null
try {
    $attachment = @(& $RctExecutable attach --disk $FrozenDiskPath)
    if ($LASTEXITCODE -ne 0 -or $attachment.Count -eq 0) { throw 'Read-only VHD attachment failed.' }
    $attached = $true
    $physical = ([string]$attachment[-1]).Trim()
    $prefix = '\\.\PhysicalDrive'
    if (-not $physical.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) { throw 'Invalid physical disk path.' }
    [int]$diskNumber = 0
    if (-not [int]::TryParse($physical.Substring($prefix.Length), [ref]$diskNumber)) { throw 'Invalid physical disk number.' }
    $physicalDisk = Get-Disk -Number $diskNumber -ErrorAction Stop
    if (-not $physicalDisk.IsReadOnly -or [uint64]$physicalDisk.Size -ne $virtualSize) {
        throw 'Physical attachment must be read-only and match the frozen virtual size.'
    }

    & $RctExecutable pack --source-raw $physical --ranges $ranges --payload $payload --metadata $metadata `
        --migration-id $MigrationId --disk-id $DiskId --sequence $Sequence `
        --reference-from $ReferenceFrom --reference-to $ReferenceTo | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Native delta packing failed.' }
    $hashText = @(& $RctExecutable hash --source-raw $physical --virtual-size $virtualSize)
    if ($LASTEXITCODE -ne 0) { throw 'Frozen logical-disk digest failed.' }
    $digest = ($hashText -join [Environment]::NewLine) | ConvertFrom-Json
    if ([uint64]$digest.virtual_size -ne $virtualSize -or $digest.sha256 -notmatch '^[a-f0-9]{64}$') {
        throw 'Frozen logical-disk digest did not attest the expected size.'
    }

    $after = Get-NativeInfo
    if (-not $after.rct_enabled -or $after.newer_changes -or $after.most_recent_rct_id -ne $targetRctId) {
        throw 'Frozen disk changed during capture; the bundle will not be published.'
    }
    $stillFrozen = Get-RecoverySnapshot
    if ($stillFrozen.VirtualSystemIdentifier -ne $vmId) { throw 'Recovery checkpoint ownership changed during capture.' }
} catch {
    $captureError = $_
} finally {
    if ($attached) {
        & $RctExecutable detach --disk $FrozenDiskPath | Out-Null
        if ($LASTEXITCODE -ne 0) {
            $original = if ($captureError) { $captureError.Exception.Message } else { 'capture succeeded' }
            throw "Native attachment cleanup failed ($original); no bundle was published."
        }
    }
}
if ($captureError) { throw $captureError }

# Publish payload first, metadata last, after capture and detach succeed. The
# caller then converts this same checkpoint and validates its VM/disk/RCT result
# against frozen_capture before advancing any migration reference.
$meta = Get-Content -LiteralPath $metadata -Raw | ConvertFrom-Json
$meta | Add-Member -NotePropertyName frozen_capture -NotePropertyValue ([ordered]@{
    recovery_snapshot_instance_id = $RecoverySnapshotInstanceID
    vm_id = $vmId
    disk_path = $FrozenDiskPath
    target_rct_id = $targetRctId
    virtual_size = $virtualSize
    full_sha256 = [string]$digest.sha256
    captured_at_utc = [DateTime]::UtcNow.ToString('o')
})
$finalPayload = Join-Path $OutputDirectory 'delta.bin'
$finalMetadata = Join-Path $OutputDirectory 'delta.json'
$pending = Join-Path $OutputDirectory 'delta.json.pending'
[IO.File]::WriteAllText($pending, ($meta | ConvertTo-Json -Depth 24) + [Environment]::NewLine, [Text.UTF8Encoding]::new($false))
Move-Item -LiteralPath $payload -Destination $finalPayload -ErrorAction Stop
Move-Item -LiteralPath $pending -Destination $finalMetadata -ErrorAction Stop
Get-Content -LiteralPath $finalMetadata -Raw
