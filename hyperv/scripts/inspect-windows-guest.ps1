# Read-only Windows destination inspection through QEMU guest agent.
# No credentials or identity/setup changes are performed. Desktop detection is
# evidence only; the operator must still confirm an ordinary sign-in.
[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$setup=Get-ItemProperty HKLM:\SYSTEM\Setup
$errors=@(Get-CimInstance Win32_PnPEntity|Where-Object {$_.ConfigManagerErrorCode -ne 0}|Select-Object Name,DeviceID,ConfigManagerErrorCode)
$drivers=@(Get-CimInstance Win32_LogicalDisk|Where-Object {$_.DriveType -eq 5}|ForEach-Object {$root=$_.DeviceID+'\qemufwcfg';if(Test-Path $root){Get-ChildItem $root -Filter qemufwcfg.cat -Recurse|ForEach-Object {$sig=Get-AuthenticodeSignature $_.FullName;@{catalog=$_.FullName;sha256=(Get-FileHash $_.FullName).Hash.ToLowerInvariant();valid=($sig.Status.ToString() -eq 'Valid');publisher=$sig.SignerCertificate.Subject}}}})
@{setup=[int]$setup.SystemSetupInProgress;oobe=[int]$setup.OOBEInProgress;audit=[int]$setup.AuditInProgress;machine_guid=(Get-ItemProperty HKLM:\SOFTWARE\Microsoft\Cryptography).MachineGuid;device_errors=$errors;desktop_session_present=(@(Get-Process explorer -ErrorAction SilentlyContinue).Count -gt 0);drivers=$drivers}|ConvertTo-Json -Depth 6 -Compress
