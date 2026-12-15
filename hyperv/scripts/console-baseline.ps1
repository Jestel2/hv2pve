# Export and flatten one frozen disk for the authenticated console worker.
# Originals and failed working copies are retained. Parent IDs are validated;
# this script never changes the active source disk or ignores an ID mismatch.
[CmdletBinding()]
param([Parameter(Mandatory)][string]$VMName,
      [Parameter(Mandatory)][string]$VMId,
      [Parameter(Mandatory)][string]$MigrationId,
      [Parameter(Mandatory)][string]$ExportRoot,
      [Parameter(Mandatory)][string]$Helper,
      [ValidateSet('ApplicationConsistent','CrashConsistent')][string]$Consistency='ApplicationConsistent')
$ErrorActionPreference='Stop'
$root=Join-Path $ExportRoot $MigrationId
if ((Get-VM -Name $VMName).Id.ToString() -ne $VMId) { throw 'Source identity changed' }
if (@(Get-VMHardDiskDrive -VMName $VMName).Count -ne 1) { throw 'Console capture currently requires one disk' }
if (Test-Path $root) { throw 'Capture directory already exists; inspect retained source state' }
New-Item -ItemType Directory $root | Out-Null
& (Join-Path $PSScriptRoot 'rct-baseline.ps1') -VMName $VMName -MigrationId $MigrationId -DestinationPath (Join-Path $root 'export') -StatePath (Join-Path $root 'state.json') -Consistency $Consistency | Out-Null
$state=Get-Content (Join-Path $root 'state.json') -Raw | ConvertFrom-Json
$base=@($state.baseline.files | Where-Object Extension -eq '.vhdx')
$leaf=@($state.baseline.files | Where-Object Extension -eq '.avhdx')
if ($base.Count -ne 1 -or $leaf.Count -ne 1) { throw 'Export chain is ambiguous' }
$work=Join-Path $root 'flatten-working'
New-Item -ItemType Directory $work | Out-Null
foreach($file in @($base[0],$leaf[0])) {
    $target=Join-Path $work ([IO.Path]::GetFileName($file.FullName))
    Copy-Item -LiteralPath $file.FullName -Destination $target
    if ((Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash.ToLowerInvariant() -ne $file.SHA256.ToLowerInvariant()) { throw 'Copied export checksum differs' }
}
$baseCopy=Join-Path $work ([IO.Path]::GetFileName($base[0].FullName))
$leafCopy=Join-Path $work ([IO.Path]::GetFileName($leaf[0].FullName))
Set-VHD -Path $leafCopy -ParentPath $baseCopy
$flat=Join-Path $root 'baseline.vhdx'
Convert-VHD -Path $leafCopy -DestinationPath $flat -VHDType Dynamic
$disk=Get-VHD $flat
if ($disk.ParentPath -or $disk.Size -ne $state.source.disks[0].VirtualSizeBytes) { throw 'Flattened baseline identity/size differs' }
$hash=(& $Helper hash --source-raw $flat --virtual-size (Get-Item $flat).Length) | ConvertFrom-Json
if ($LASTEXITCODE -ne 0) { throw 'Baseline hashing failed' }
@{path=$flat;sha256=$hash.sha256;length=(Get-Item $flat).Length} | ConvertTo-Json | Set-Content (Join-Path $root 'flat.json') -Encoding utf8
