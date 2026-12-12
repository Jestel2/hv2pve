[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$VMName,
    [Parameter(Mandatory)][string]$MigrationId,
    [Parameter(Mandatory)][string]$BaseReferencePointInstanceID,
    [Parameter(Mandatory)][string]$DiskId,
    [Parameter(Mandatory)][uint64]$Sequence,
    [Parameter(Mandatory)][string]$OutputDirectory,
    [string]$RctExecutable = (Join-Path $PSScriptRoot '..\..\native\Hv2Pve.Rct\bin\Release\net8.0-windows\Hv2Pve.Rct.exe'),
    [ValidateRange(10,86400)][int]$TimeoutSeconds = 3600
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
Import-Module Hyper-V -ErrorAction Stop
$namespace = 'root/virtualization/v2'
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
if (-not ([Security.Principal.WindowsPrincipal]::new($identity)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Native source capture must run elevated on the Hyper-V host.'
}
if (Test-Path -LiteralPath $OutputDirectory) { throw 'Native sync output already exists; inspect the prior capture before retrying.' }
if (-not (Test-Path -LiteralPath $RctExecutable)) { throw 'Native executable is missing.' }
$captureScript = Join-Path $PSScriptRoot 'native-delta.ps1'
if (-not (Test-Path -LiteralPath $captureScript)) { throw 'Native capture script is missing.' }

function Complete-ProviderOperation($Result, [string]$ResultClass) {
    # Preserve provider jobs/checkpoints on errors or timeouts. Retrying must
    # inspect that state; never create another checkpoint merely to hide a
    # failed capture. Resolve only this operation's exact affected element.
    if ($Result.ReturnValue -eq 4096 -and $Result.Job) {
        $job = $Result.Job
        $deadline = [DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
        do {
            $job = Get-CimInstance -InputObject $job
            if ($job.JobState -in 7,8,9,10) { break }
            if ([DateTime]::UtcNow -ge $deadline) { throw "Provider job timed out: $($job.InstanceID)" }
            Start-Sleep -Milliseconds 500
        } while ($true)
        if ($job.JobState -ne 7 -or $job.ErrorCode -ne 0) {
            throw "Provider job failed: $($job.ErrorCode) $($job.ErrorDescription)"
        }
        $items = @(Get-CimAssociatedInstance -InputObject $job -ResultClassName $ResultClass)
    } elseif ($Result.ReturnValue -eq 0) {
        $property = if ($ResultClass -eq 'Msvm_VirtualSystemSettingData') { 'ResultingSnapshot' } else { 'ResultingReferencePoint' }
        $items = @(Get-CimInstance -InputObject $Result.$property)
    } else {
        throw "Provider operation rejected: $($Result.ReturnValue)"
    }
    if ($items.Count -ne 1) { throw "Provider operation did not resolve exactly one $ResultClass." }
    return $items[0]
}

$vm = Get-VM -Name $VMName -ErrorAction Stop
$vmId = $vm.Id.ToString()
$escapedBase = $BaseReferencePointInstanceID.Replace("'", "''")
$base = @(Get-CimInstance -Namespace $namespace -ClassName Msvm_VirtualSystemReferencePoint -Filter "InstanceID='$escapedBase'")
if ($base.Count -ne 1 -or $base[0].VirtualSystemIdentifier -ne $vmId -or $base[0].ReferencePointType -ne 2 -or
    @($base[0].VirtualDiskIdentifiers).Count -ne 1 -or @($base[0].ResilientChangeTrackingIdentifiers).Count -ne 1) {
    throw 'Native sync requires one RCT base disk for this exact VM.'
}
$existing = @(Get-CimInstance -Namespace $namespace -ClassName Msvm_VirtualSystemSettingData |
    Where-Object { $_.VirtualSystemIdentifier -eq $vmId -and $_.VirtualSystemType -eq 'Microsoft:Hyper-V:Snapshot:Recovery' })
if ($existing.Count -ne 0) { throw 'An existing recovery checkpoint must be inspected before another native capture.' }
$system = Get-CimInstance -Namespace $namespace -ClassName Msvm_ComputerSystem -Filter "Name='$vmId'"
$service = Get-CimInstance -Namespace $namespace -ClassName Msvm_VirtualSystemSnapshotService

# This entry point explicitly requests and validates crash consistency. The
# application-consistency gate is separate; never silently downgrade a request.
$created = Invoke-CimMethod -InputObject $service -MethodName CreateSnapshot -Arguments @{
    AffectedSystem=$system; SnapshotSettings=$null; SnapshotType=[uint16]32768; ResultingSnapshot=$null
}
$snapshot = Complete-ProviderOperation $created 'Msvm_VirtualSystemSettingData'
if ($snapshot.VirtualSystemType -ne 'Microsoft:Hyper-V:Snapshot:Recovery' -or $snapshot.VirtualSystemIdentifier -ne $vmId) {
    throw 'Unexpected recovery-checkpoint identity; preserve it for inspection.'
}
$disks = @(Get-CimAssociatedInstance -InputObject $snapshot -ResultClassName Msvm_StorageAllocationSettingData |
    Where-Object { $_.ResourceSubType -eq 'Microsoft:Hyper-V:Virtual Hard Disk' })
if ($disks.Count -ne 1 -or @($disks[0].HostResource).Count -ne 1) {
    throw "Recovery checkpoint '$($snapshot.InstanceID)' has no unambiguous single-disk view."
}
$parameters = @{
    FrozenDiskPath=[string]$disks[0].HostResource[0]
    RctId=[string]$base[0].ResilientChangeTrackingIdentifiers[0]
    MigrationId=$MigrationId; DiskId=$DiskId; Sequence=$Sequence
    ReferenceFrom=$BaseReferencePointInstanceID; ReferenceTo=[string]$snapshot.InstanceID
    RecoverySnapshotInstanceID=[string]$snapshot.InstanceID
    OutputDirectory=$OutputDirectory; RctExecutable=$RctExecutable
}
try {
    $text = @(& $captureScript @parameters)
    $metadata = ($text -join [Environment]::NewLine) | ConvertFrom-Json
} catch {
    throw "Native capture failed; recovery checkpoint '$($snapshot.InstanceID)' remains for inspection: $($_.Exception.Message)"
}

$converted = Invoke-CimMethod -InputObject $service -MethodName ConvertToReferencePoint -Arguments @{
    AffectedSnapshot=$snapshot; ReferencePointSettings=$null; ResultingReferencePoint=$null
}
$point = Complete-ProviderOperation $converted 'Msvm_VirtualSystemReferencePoint'
if ($point.InstanceID -ne $snapshot.InstanceID -or $point.VirtualSystemIdentifier -ne $vmId -or
    $point.ReferencePointType -ne 2 -or $point.ConsistencyLevel -ne 2 -or
    @($point.ResilientChangeTrackingIdentifiers).Count -ne 1 -or @($point.VirtualDiskIdentifiers).Count -ne 1 -or
    $point.ResilientChangeTrackingIdentifiers[0] -ne $metadata.frozen_capture.target_rct_id -or
    $point.VirtualDiskIdentifiers[0] -ne $base[0].VirtualDiskIdentifiers[0]) {
    throw "Converted reference point '$($point.InstanceID)' does not match the native capture; preserve it and do not apply."
}

# A distinct receipt proves conversion matched the capture. Destination apply
# requires both immutable bundle and receipt; this producer never advances the
# authoritative source reference or removes the base before destination proof.
$receipt = [ordered]@{
    verified=$true; instance_id=[string]$point.InstanceID; vm_id=$vmId
    virtual_disk_identifier=[string]$point.VirtualDiskIdentifiers[0]
    target_rct_id=[string]$point.ResilientChangeTrackingIdentifiers[0]; consistency_level=2
    metadata_sha256=(Get-FileHash (Join-Path $OutputDirectory 'delta.json') -Algorithm SHA256).Hash.ToLowerInvariant()
    full_sha256=[string]$metadata.frozen_capture.full_sha256
}
[IO.File]::WriteAllText((Join-Path $OutputDirectory 'reference.json'), ($receipt | ConvertTo-Json -Depth 6), [Text.UTF8Encoding]::new($false))
[ordered]@{
    mode='native-rct'; sequence=$Sequence; reference_from=$BaseReferencePointInstanceID
    reference_to=[string]$point.InstanceID; range_count=@($metadata.ranges).Count
    payload_size=$metadata.payload_size; output_directory=$OutputDirectory; reference_verified=$receipt
    status='CAPTURED_PENDING_DESTINATION_VERIFY'
} | ConvertTo-Json -Depth 8
