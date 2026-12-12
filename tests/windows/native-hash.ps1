#Requires -Version 7.0
[CmdletBinding()]
param([Parameter(Mandatory)][string]$NativeExecutable)

$ErrorActionPreference = 'Stop'
$executable = (Resolve-Path -LiteralPath $NativeExecutable).ProviderPath
$temporary = Join-Path ([IO.Path]::GetTempPath()) ('hv2pve-hash-test-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $temporary | Out-Null
$inputPath = Join-Path $temporary 'raw.bin'

function Invoke-HashProbe([string]$Size) {
    $start = [Diagnostics.ProcessStartInfo]::new()
    $start.FileName = $executable
    $start.UseShellExecute = $false
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    foreach ($argument in @('hash', '--source-raw', $inputPath, '--virtual-size', $Size)) {
        $start.ArgumentList.Add($argument)
    }
    $process = [Diagnostics.Process]::Start($start)
    try {
        $stdout = $process.StandardOutput.ReadToEnd()
        $stderr = $process.StandardError.ReadToEnd()
        $process.WaitForExit()
        return [pscustomobject]@{ ExitCode=$process.ExitCode; Output=$stdout; Error=$stderr }
    } finally {
        $process.Dispose()
    }
}

try {
    # Trailing data is intentional: the command must hash the attested logical
    # length, not the complete container/file. This fixture needs no Hyper-V.
    [IO.File]::WriteAllBytes($inputPath, [byte[]]((0..255) + (0..255) + (0..255)))
    $prefix = Invoke-HashProbe '256'
    if ($prefix.ExitCode -ne 0) { throw $prefix.Error }
    $result = $prefix.Output | ConvertFrom-Json
    if ($result.virtual_size -ne 256 -or
        $result.sha256 -ne '40aff2e9d2d8922e47afd4648e6967497158785fbd1da870e7110266bf944880') {
        throw 'Native hash did not match the known 256-byte prefix digest.'
    }
    $truncated = Invoke-HashProbe '1024'
    if ($truncated.ExitCode -eq 0 -or $truncated.Error -notlike '*ended before*') {
        throw 'Native hash accepted a device shorter than its attested virtual size.'
    }
    $zero = Invoke-HashProbe '0'
    if ($zero.ExitCode -eq 0 -or $zero.Error -notlike '*positive disk length*') {
        throw 'Native hash accepted a zero logical-disk length.'
    }
    Write-Output 'Native hash prefix, truncation and zero-length contracts passed.'
} finally {
    Remove-Item -LiteralPath $temporary -Recurse -Force
}
