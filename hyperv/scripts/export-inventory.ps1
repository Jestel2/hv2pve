# Read-only source inventory for the console. Run on an authorized Hyper-V host.
# No checkpoint, disk modification, credential export or guest command is issued.
[CmdletBinding()]
param([string[]]$VMName)
$ErrorActionPreference = 'Stop'
$vms = if ($VMName) { @(Get-VM -Name $VMName) } else { @(Get-VM) }
$sources = @($vms | ForEach-Object {
    $vm = $_
    $disks = @(Get-VMHardDiskDrive -VM $vm | ForEach-Object {
        $disk = Get-VHD -Path $_.Path
        [pscustomobject]@{ Path=$_.Path; VirtualSizeBytes=$disk.Size; ControllerType=$_.ControllerType.ToString() }
    })
    [pscustomobject]@{
        id=$vm.Id.ToString(); name=$vm.Name; host=$env:COMPUTERNAME
        generation=$vm.Generation; status=$vm.State.ToString()
        processor_count=(Get-VMProcessor -VM $vm).Count
        memory_startup_bytes=(Get-VMMemory -VM $vm).Startup; disks=$disks
    }
})
[pscustomobject]@{ observed_at=[DateTime]::UtcNow.ToString('o'); sources=$sources } | ConvertTo-Json -Depth 6
