# Offline Windows release checks. Never modify the supplied release files.
param([Parameter(Mandatory)][string]$ArchiveDir)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
$installer = Join-Path $PSScriptRoot '..\scripts\install.ps1'
$archive = 'stratopass-windows-x86_64.zip'
$root = [IO.Directory]::CreateTempSubdirectory('stratopass-install-').FullName
$release = Join-Path $root 'local release'
$prefix = Join-Path $root 'custom prefix'
$exe = Join-Path $prefix 'bin\stratopass.exe'
$savedEnv = @{}

function Invoke-InstallCheck([string]$Target, [string]$ExpectedError) {
    $output = pwsh -NoProfile -NonInteractive -Command {
        param($Path, $Source, $Destination)
        function Invoke-WebRequest { throw 'Unexpected download in offline installer' }
        try {
            & $Path -From $Source -Prefix $Destination
        } catch {
            Write-Output $_.Exception.Message
            exit 1
        }
    } -Args $installer, $release, $Target
    if ($ExpectedError) {
        if ($LASTEXITCODE -eq 0 -or ($output -join ' ') -notmatch $ExpectedError) {
            throw "Expected '$ExpectedError' when installing into $Target. Got $output"
        }
    } elseif ($LASTEXITCODE -ne 0) {
        throw "Installation failed in $Target. Got $output"
    }
}

try {
    # Confine default install paths and child process caches to the fixture too.
    $sandbox = @{
        HOME = $root; USERPROFILE = $root; LOCALAPPDATA = $root; APPDATA = $root
        TEMP = $root; TMP = $root; STRATO_STATE = Join-Path $root 'state'
        POWERSHELL_TELEMETRY_OPTOUT = '1'; POWERSHELL_UPDATECHECK = 'Off'
        PSModuleAnalysisCachePath = Join-Path $root 'module-cache'
    }
    foreach ($key in $sandbox.Keys) {
        $savedEnv[$key] = [Environment]::GetEnvironmentVariable($key)
        [Environment]::SetEnvironmentVariable($key, $sandbox[$key])
    }
    $null = New-Item -ItemType Directory -Path $release
    foreach ($name in 'SHA256SUMS', $archive) {
        Copy-Item -LiteralPath (Join-Path $ArchiveDir $name) -Destination $release
    }

    Invoke-InstallCheck $prefix
    $hash = (Get-FileHash -LiteralPath $exe).Hash
    Invoke-InstallCheck $prefix
    if ((Get-FileHash -LiteralPath $exe).Hash -ne $hash) { throw 'Reinstall changed the executable' }
    $reported = @(& $exe --version)
    if ($LASTEXITCODE -ne 0 -or $reported.Count -ne 1 -or $reported[0] -cne 'stratopass 0.2.0') {
        throw "Unexpected installed version. Got $reported"
    }

    [IO.File]::WriteAllText($exe, 'unrelated executable')
    Invoke-InstallCheck $prefix 'Refusing to replace'
    if ([IO.File]::ReadAllText($exe) -cne 'unrelated executable') { throw 'Existing file was changed' }

    $bad = Join-Path $root 'bad checksum'
    [IO.File]::WriteAllText((Join-Path $release 'SHA256SUMS'), ('0' * 64) + "  $archive`n")
    Invoke-InstallCheck $bad 'SHA-256 mismatch'
    if (Test-Path -LiteralPath (Join-Path $bad 'bin\stratopass.exe')) { throw 'Installed unverified file' }
} finally {
    foreach ($key in $savedEnv.Keys) {
        [Environment]::SetEnvironmentVariable($key, $savedEnv[$key])
    }
    Remove-Item -LiteralPath $root -Recurse -Force
}
exit 0
