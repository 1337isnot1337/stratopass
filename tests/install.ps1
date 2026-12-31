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

function Invoke-InstallCheck([string]$Target, [string]$ExpectedError, [string]$PathEntry) {
    $output = pwsh -NoProfile -NonInteractive -Command {
        param($Path, $Source, $Destination, $Entry)
        function Invoke-WebRequest { throw 'Unexpected download in offline installer' }
        try {
            if ($Entry) { $env:PATH += ";$Entry" }
            $before = $env:PATH
            & $Path -From $Source -Prefix $Destination
            if ($env:PATH -cne $before) { throw 'Installer changed PATH' }
        } catch {
            Write-Output $_.Exception.Message
            exit 1
        }
    } -Args $installer, $release, $Target, $PathEntry
    if ($ExpectedError) {
        if ($LASTEXITCODE -eq 0 -or ($output -join ' ') -notmatch $ExpectedError) {
            throw "Expected '$ExpectedError' when installing into $Target. Got $output"
        }
    } elseif ($LASTEXITCODE -ne 0) {
        throw "Installation failed in $Target. Got $output"
    } else {
        return $output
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

    # First validate the supplied manifest unchanged. A similarly named directory
    # on PATH must not suppress the installation hint.
    $bin = Join-Path $prefix 'bin'
    $hint = "Add $bin to PATH."
    $messages = Invoke-InstallCheck $prefix -PathEntry "$bin-old"
    if ($messages -notcontains $hint) { throw "Missing PATH hint. Got $messages" }
    $hash = (Get-FileHash -LiteralPath $exe).Hash

    # Model the combined release manifest, using a GNU binary record for the zip.
    $sums = Join-Path $release 'SHA256SUMS'
    $digest = (Get-FileHash -LiteralPath (Join-Path $release $archive)).Hash
    $others = foreach ($platform in 'linux-arm64', 'linux-x86_64', 'macos-arm64', 'macos-x86_64') {
        ('0' * 64) + "  stratopass-$platform.tar.gz"
    }
    [IO.File]::WriteAllLines($sums, [string[]]($others + "$digest *$archive"))
    $messages = Invoke-InstallCheck $prefix -PathEntry '  "%LOCALAPPDATA%/CUSTOM PREFIX/BIN/"  '
    if ($messages -contains $hint) { throw 'Redundant PATH hint for equivalent directory' }
    if ((Get-FileHash -LiteralPath $exe).Hash -ne $hash) { throw 'Reinstall changed the executable' }
    $reported = @(& $exe --version)
    if ($LASTEXITCODE -ne 0 -or $reported.Count -ne 1 -or $reported[0] -cne 'stratopass 0.2.0') {
        throw "Unexpected installed version. Got $reported"
    }

    [IO.File]::WriteAllText($exe, 'unrelated executable')
    Invoke-InstallCheck $prefix 'Refusing to replace'
    if ([IO.File]::ReadAllText($exe) -cne 'unrelated executable') { throw 'Existing file was changed' }

    # Junctions need no symlink privilege. Include a dangling prefix as well
    # as live links at both remaining installation boundaries.
    $linked = Join-Path $root 'linked prefix'
    $redirect = Join-Path $root 'redirect'
    foreach ($link in $linked, (Join-Path $linked 'bin'), (Join-Path $linked 'bin\stratopass.exe')) {
        $null = [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($link))
        $null = [IO.Directory]::CreateDirectory($redirect)
        $null = New-Item -ItemType Junction -Path $link -Target $redirect
        try {
            if ($link -eq $linked) { [IO.Directory]::Delete($redirect) }
            Invoke-InstallCheck $linked 'Refusing a link at'
        } finally {
            [IO.Directory]::Delete($link)
        }
    }
    if (Get-ChildItem -LiteralPath $redirect -Force) { throw 'Wrote through a junction' }

    $bad = Join-Path $root 'bad checksum'
    [IO.File]::AppendAllText($sums, "$digest  $archive`n")
    Invoke-InstallCheck $bad 'Expected one checksum'
    [IO.File]::WriteAllLines($sums, [string[]]$others)
    Invoke-InstallCheck $bad 'Expected one checksum'
    [IO.File]::WriteAllText($sums, ('0' * 64) + "  $archive`n")
    Invoke-InstallCheck $bad 'SHA-256 mismatch'
    if (Test-Path -LiteralPath (Join-Path $bad 'bin\stratopass.exe')) { throw 'Installed unverified file' }
} finally {
    foreach ($key in $savedEnv.Keys) {
        [Environment]::SetEnvironmentVariable($key, $savedEnv[$key])
    }
    Remove-Item -LiteralPath $root -Recurse -Force
}
exit 0
