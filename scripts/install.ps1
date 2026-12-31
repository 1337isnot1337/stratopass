# Install the pinned Windows x64 executable without changing PATH.
[CmdletBinding()]
param(
    [ValidateNotNullOrEmpty()][string]$From,
    [ValidateNotNullOrEmpty()][string]$Prefix
)

$ErrorActionPreference = 'Stop'
if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT -or
    [Runtime.InteropServices.RuntimeInformation]::OSArchitecture -ne 'X64') {
    throw 'Windows x64 is required'
}

$version = '0.2.0'
$archive = 'stratopass-windows-x86_64.zip'
$base = "https://github.com/1337isnot1337/stratopass/releases/download/v$version"
if (-not $Prefix) { $Prefix = Join-Path $env:LOCALAPPDATA 'StratoPass' }
$Prefix = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Prefix)
$bin = Join-Path $Prefix 'bin'
$dest = Join-Path $bin 'stratopass.exe'
foreach ($path in $Prefix, $bin, $dest) {
    if ((Test-Path -LiteralPath $path) -and
        ((Get-Item -LiteralPath $path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Refusing a link at $path"
    }
}

$null = [IO.Directory]::CreateDirectory($bin)
$stage = Join-Path $bin ('.stratopass-' + [guid]::NewGuid().ToString('N'))
$null = New-Item -ItemType Directory -Path $stage
try {
    foreach ($name in 'SHA256SUMS', $archive) {
        $target = Join-Path $stage $name
        if ($From) {
            Copy-Item -LiteralPath (Join-Path $From $name) -Destination $target
        } else {
            Invoke-WebRequest -UseBasicParsing -Uri "$base/$name" -OutFile $target -TimeoutSec 180
        }
    }

    # Accept exactly one GNU text or binary record for this archive.
    $pattern = '^[0-9a-fA-F]{64} [ *]' + [regex]::Escape($archive) + '$'
    $records = @(Get-Content -LiteralPath (Join-Path $stage 'SHA256SUMS') |
        Where-Object { $_ -cmatch $pattern })
    if ($records.Count -ne 1) { throw "Expected one checksum for $archive" }

    Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem
    $exe = Join-Path $stage 'stratopass.exe'
    $stream = [IO.File]::OpenRead((Join-Path $stage $archive))
    try {
        $hash = (Get-FileHash -InputStream $stream -Algorithm SHA256).Hash
        if ($hash -ne $records[0].Substring(0, 64)) { throw "SHA-256 mismatch for $archive" }
        $stream.Position = 0
        $zip = [IO.Compression.ZipArchive]::new($stream, [IO.Compression.ZipArchiveMode]::Read)
        try {
            $entries = @($zip.Entries | Where-Object { $_.FullName.Replace('\', '/') -ceq 'bin/stratopass.exe' })
            if ($entries.Count -ne 1) { throw 'Expected one bin/stratopass.exe' }
            [IO.Compression.ZipFileExtensions]::ExtractToFile($entries[0], $exe)
        } finally { $zip.Dispose() }
    } finally { $stream.Dispose() }

    $reported = @(& $exe --version)
    if ($LASTEXITCODE -ne 0 -or $reported.Count -ne 1 -or $reported[0] -cne "stratopass $version") {
        throw "Expected stratopass $version"
    }

    # Allow an identical reinstall. Never run or overwrite an existing executable.
    if ([IO.File]::Exists($dest)) {
        if ((Get-FileHash -LiteralPath $dest).Hash -ne (Get-FileHash -LiteralPath $exe).Hash) {
            throw "Refusing to replace $dest"
        }
    } else {
        [IO.File]::Move($exe, $dest)
    }
    Write-Output "Installed stratopass $version at $dest"
} finally {
    Remove-Item -LiteralPath $stage -Recurse -Force
}
