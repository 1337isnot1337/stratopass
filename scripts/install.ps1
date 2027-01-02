# Install the pinned native Windows executable without changing PATH.
[CmdletBinding()]
param(
    [ValidateNotNullOrEmpty()][string]$From,
    [ValidateNotNullOrEmpty()][string]$Prefix
)

$ErrorActionPreference = 'Stop'
if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) { throw 'Windows is required' }
# Choose the OS architecture even if pwsh itself runs under emulation.
$arch = switch ([Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString()) {
    'X64'   { 'x86_64' }
    'Arm64' { 'arm64' }
    default { throw 'Windows x64 or ARM64 is required' }
}

$version = '0.3.38'
$archive = "stratopass-windows-$arch.zip"
# SHA-256 of bin/stratopass.exe in the official v0.2.0 Windows x64 zip.
$previous = '820ac9f4f64f79d5c2a0dffbb6c3072f50703eaa49ac9c5e954ce3be6739fd6a'
# Native executable hashes from v0.3.0, v0.3.1, and v0.3.3 through v0.3.12 plus v0.3.14 through v0.3.37 in release order.
$native = @{
    'x86_64' = @(
        '8a28fc058e34fcbcc426a8e76727d420e1768272012bffa0343a92a2042dc77c',
        '0c99d2b710a21bd475e73b52f2b6c43c230e1af108019ebeaed1b1d49747cea5',
        '9dd50a8086d5be0a6b696b2da61f64ac854c59aee366fd809a164b09e194157a',
        '28beac2ab497c943280960a3200a9d74b87d79b269cececf17b58d74e63b0278',
        'ee30b485cb2f310601d92d92f48cc041a4e126163c6ec3364faf49c9f6378af0',
        '31f9ad40c6c5c523d90685d6898c69ea6c647fa82fe1eca31dd22bc573bbb190',
        '5b3a806086b8ef7856dfacce7bd24181461919a5d1f4e34fb22dee76877b9c83',
        '5e691991224334792a0162e9b290cfa8ccc224075001cc9c6cee90ff151b0f80',
        'c8bf592cd114b59ff8c75864620dfb51bb0f6455941008b37d4318863411b3c9',
        'd841cdacd97f297cc9f7dcf8bcb00f6b2875d055e86f5e66e65d961c39b8783d',
        '23f2455389d51ebd0fb8af8610a1875ef44c04482043009042bb74f556ce58ca',
        'c6ecd94441a3f457e0bfa8f06c810ae45ffae3383267d59df031128b0a15b65e',
        'c3cd0e4a3afdcea5f794f6f95617a2027c5f478753a34980e66313db3678b2fb',
        '74294f340f96a69bbf041f63cad7265b6e723b38c73b5ff3bc247415ce9217b6',
        'b1e949c2f21af4e886f325424a26c72dadd6623e85f9b009eba7f026e974987f',
        'f7c2aadfbb3684782f4e7aef0ae6bc461a25b8e37a3a57383a22b687bf21c6d5',
        '329df182195126e20babcfd1338ae9d951d2c752f777decc7c7410c928e1ca31',
        '33ab8d5b03892416598e70cd3262e7b2507ec38bae5910031776f72500d293a8',
        'e3dbd627d6331187a86d59fec8b432822b1acd0328c407902b75cb4d2984a685',
        'be9eb4076f7782092a4ea1295e32d1bbad573afbfd3385d408c0646cb017c99b',
        '7148e88a2c4572f0165e4c007bf446fc2d8859bdb352c696e859caf6e5c4dc18',
        'c4ac27e46d2cee3718651ca5a160e0cdea6cba4031a026a6b6f605af0a914b27',
        '985204ecfbe755494d7cc0275043d04b34b50c4aeca105367f455fc4c4074c23',
        '18ed0c34d4e59a76e35b5047c61a5caba12f4bc3c0747ccd88e103366060c062',
        '90c748d31d60481637d6e620a3e99d6f1e3003b8d3f2edd74c43347e5bc24dd5',
        'd47ca153e44b775981c509962d1b7060a3e9a074b089aa52fd17211f235d6045',
        'a34f36a499477ca72abcde1f6fe00948716535569255a8d3ca5da50b157c5ac2',
        '514e085725de512ea0d85b79f7936c2830a40a40df37e9b4e47f831f09cec223',
        '81bb9e2b02fec3f7e41afcbe0623d2aeebb786502f7953599365ad8f744a4ccc',
        '9e43aeb3249c1ca4b719eb8001ddfe3161d8704c303471737d55f038ab1a973e',
        '0d1a471c5f5e8d2e4feee992515d701e515da515809571795437833b78f2bce4',
        'd543463f42d641178ab609dfb6d7281ff12a11584071ca19f7f02be96567a9f3',
        '3558c8c664163276b7b9e5c042f0b53c03e4d640f6d73dc23d43fcd4585d4631',
        '3be2ef8e49bed4873a530d21e858d4d979b7bfec04643b7f6b80df5ad5b65c30',
        '858f91bb5ee1ee3da72fdea08b411e5e8ce1d702956687f4b819298d58210add',
        '065414ae4be3a88dab7d5f17f321c9789fbcd758cdf38a44dbb82a8b78983b91'
    )
    'arm64' = @(
        '26d8b399df6c4da6f1fe7ed1910df1f2ede596bd653b5e6695de01917596c9d0',
        '6d1fba440dcc053fc7a2c6361b7795dd618bb4c2e466c273c4f00497388129b0',
        '23235abf2f92c09c00e0ac800959cc57c23424c4a50066b98aac552d7255af7e',
        '55fefd45d492ecfcc77f78bfdbe1a0f8c9455230b1eb60ab6ab66bb80badd68b',
        '0332a006980221979e5f9ecb9b48a414a1b6cad1f8efe09b77471522e12bca3f',
        '59d9025d8ae9a58196ee9d6d81ad1e2ca144d975ed88ed3bd846598613feec66',
        'd0815ab5e2d7ac69814bdbc9c01793006b960e1f12949132ea97476bc56819bf',
        '5ba9b284c76ead9c18ea987db0426e5b9af87ee00599ba3988fb5447508e47e7',
        'b897d2deac8d67261b62adca6eb01fa6753b7ae1de5f958963ed55838dac1af3',
        'd7d9ff20d90ff9c34b0afd56ae5088255a52ee663cfb024049cd44695d1a8c48',
        '4b26ad099c2c1f5c25ee6e6644511eabf014de6bd54e19b268680dbed7f0e0f4',
        '10a956c8f21716837739e52007a1c6f2c277c6e39df6ec4e8555ef7fa399e805',
        '656ccc98c20a567a8e8248df90de973433483b89b405274f8754963dc9c210e1',
        '933700905d6f74f2622e3826093f7e134640497bd1919ddc6d4402b232fb942c',
        'bd230f70b5fc59b0001a561b8b21fdd8fc8ad7ce234fe19203a28064d6ba7804',
        '1d9473ea4394019e803b30a3ab5c7c82d48adefbf2d776d399c3a6e3716309a3',
        '0372396fcdbfa6fd5643b877c22eda383363e3b91ef05cd02667f81735065180',
        'd306cc6ca604723517e4c3917d385664204ab264279bd9227bf73f46c5a0e3eb',
        '39d84466f74bfc5f56d7da6c1df542a38edf072f4b68fd36ed8172e588ebf086',
        'b7bb5abf1e315b5cc8447741904b733cdd1bf06dbc9a390d5cb4fcd53695b70b',
        '57a770d716fac0c3b7e8b705904b45ecb20879270adda6dd4b8ca9841615b66a',
        'a444ba11e04098acad1ed4ec0f2be1629cac6e2868b7ba265b27782dfbb6d6e7',
        'f2b7badaed73b19cbe4fd76d158d5c7baf9bbefe86617d5cd81f472b1e0c61e2',
        '98220318cecb4a9533e9c64f5f00fcf4c52d9d246476081a74409859d2819e9d',
        'f8b65d0ec5dad6bbdeed876147250fb116d7c15dc1f55c9e8a7380ec08d7af97',
        'b3d366ed5e85a0e40024dd628366ba42129b3202de54c2cee6c013b55ecdd26a',
        '48432faa3be02032c7925949210b8c4ecd9ea97f0ab1588b799206843abac771',
        'a07a164a958106fe6e34ee84383d542dba8d3d3cbab127f8faaa2f59de544fc6',
        '66f40d8fa2f8f3dc8512c990a4e18be2cab51b1bdec0bf7989283dc3f914b741',
        'b381ea488a01cbc7d977bbd61ad2b3cc478d0489d9af200ed292946ebd6db47f',
        'd07642f2381fd21da714327a6d9ad4ea41f9dd977df6a77ac051ae7fdb5138dc',
        '7a56e84ff5a8fa1f087bc8c054bba88a88f94c2b14691cba021ed87b94f202b0',
        '1d4dce8d8779967d206cee22d0727b4c6920d0cdafdd8dc2196244212a6e6bcf',
        'f63b966872e7ab27c7695adc52c1322c616b1b92bad6f8140056ccd202fb42b6',
        '18c292a93b26a3fad0cea2d03302527c38e5d7528fc3fb9be2ccbd1e3ecf2052',
        '7c763ffde2269cd9c715eba3a7bed37069f2c8f6e77835cd189f23d9c47fa932'
    )
}
$base = "https://github.com/1337isnot1337/stratopass/releases/download/v$version"
if (-not $Prefix) { $Prefix = Join-Path $env:LOCALAPPDATA 'StratoPass' }
$Prefix = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Prefix)
$bin = Join-Path $Prefix 'bin'
$dest = Join-Path $bin 'stratopass.exe'
$receipt = ':StratoPass.Verified'
$context = [Text.Encoding]::UTF8.GetBytes("$base/$archive")

function Assert-StratoPassInstallPaths {
    # Check each ancestor before inspecting any path beneath it.
    $paths = [Collections.Generic.Stack[string]]::new()
    for ($path = $dest; $path; $path = [IO.Path]::GetDirectoryName($path)) {
        $paths.Push($path)
    }
    foreach ($path in $paths) {
        # Read the link's own attributes, even if its target is missing.
        try { $attributes = [IO.File]::GetAttributes($path) }
        catch [IO.FileNotFoundException], [IO.DirectoryNotFoundException] { continue }
        if ($attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw "Refusing a link at $path"
        }
        if ($path -eq $dest -and ($attributes -band [IO.FileAttributes]::Directory)) {
            throw "Refusing to replace $path"
        }
    }
}

# Only a previous verified download for this user, version and architecture
# can skip the network. Never run the installed file to identify it.
function Test-StratoPassReceipt {
    try {
        $reader = [IO.BinaryReader]::new([IO.File]::OpenRead($dest + $receipt))
        try { $blob = $reader.ReadBytes(4097) } finally { $reader.Dispose() }
        if ($blob.Length -gt 4096) { return $false }
        Add-Type -AssemblyName System.Security.Cryptography.ProtectedData
        $bytes = [Security.Cryptography.ProtectedData]::Unprotect($blob, $context, 'CurrentUser')
        return [Text.Encoding]::ASCII.GetString($bytes) -ceq (Get-FileHash -LiteralPath $dest -Algorithm SHA256).Hash
    } catch { return $false }
}

function Repair-StratoPassReceipt([string]$ExpectedHash, [byte[]]$ProtectedHash) {
    try {
        # Deny writes and replacement of the executable while checking its bytes
        # and updating only its named stream. Hard links would share that stream.
        Assert-StratoPassInstallPaths
        $pin = [IO.File]::OpenRead($dest)
        try {
            if ((Get-FileHash -InputStream $pin -Algorithm SHA256).Hash -cne $ExpectedHash) { return }
            $item = Get-Item -LiteralPath $dest -Force
            $linkType = $item.PSObject.Properties['LinkType']
            if ($null -eq $linkType -or $linkType.Value) { return }
            Assert-StratoPassInstallPaths
            [IO.File]::WriteAllBytes($dest + $receipt, $ProtectedHash)
        } finally { $pin.Dispose() }
    } catch { Write-Verbose 'Could not repair the optional download receipt.' }
}

function Write-StratoPassInstallResult {
    Write-Output "Installed stratopass $version at $dest"
    $dirs = $env:PATH -split ';' | ForEach-Object {
        [Environment]::ExpandEnvironmentVariables($_.Trim().Trim('"')).Replace('/', '\').TrimEnd('\')
    }
    if ($dirs -notcontains $bin) { Write-Output "Add $bin to PATH." }
}

Assert-StratoPassInstallPaths
if (-not $From -and [IO.File]::Exists($dest) -and (Test-StratoPassReceipt)) {
    Write-StratoPassInstallResult
    return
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
            $entries = @($zip.Entries | Where-Object { [string]::Equals($_.FullName.Replace('\', '/'), 'bin/stratopass.exe', [StringComparison]::Ordinal) })
            if ($entries.Count -ne 1) { throw 'Expected one bin/stratopass.exe' }
            [IO.Compression.ZipFileExtensions]::ExtractToFile($entries[0], $exe)
        } finally { $zip.Dispose() }
    } finally { $stream.Dispose() }

    $reported = @(& $exe --version)
    if ($LASTEXITCODE -ne 0 -or $reported.Count -ne 1 -or $reported[0] -cne "stratopass $version") {
        throw "Expected stratopass $version"
    }

    # Keep the receipt on the staged file, so moving it publishes both together.
    # Without DPAPI or named streams, future installs verify the download again.
    $incoming = (Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash
    $downloadReceipt = $null
    if (-not $From) {
        try {
            Add-Type -AssemblyName System.Security.Cryptography.ProtectedData
            $bytes = [Text.Encoding]::ASCII.GetBytes($incoming)
            $blob = [Security.Cryptography.ProtectedData]::Protect($bytes, $context, 'CurrentUser')
            [IO.File]::WriteAllBytes($exe + $receipt, $blob)
            $downloadReceipt = $blob
        } catch { Write-Verbose 'Could not store the optional download receipt.' }
    }

    # Only the pinned release may be replaced. A receipt never authorizes upgrades.
    Assert-StratoPassInstallPaths
    if ([IO.File]::Exists($dest)) {
        $current = (Get-FileHash -LiteralPath $dest -Algorithm SHA256).Hash
        if ($current -ne $incoming) {
            if ($current -ne $previous -and $current -notin $native[$arch]) { throw "Refusing to replace $dest" }
            Assert-StratoPassInstallPaths
            try { [IO.File]::Replace($exe, $dest, [NullString]::Value) }
            catch [IO.IOException] { throw "Cannot upgrade $dest. $($_.Exception.Message)" }
        } elseif ($null -ne $downloadReceipt) {
            Repair-StratoPassReceipt -ExpectedHash $incoming -ProtectedHash $downloadReceipt
        }
    } else {
        [IO.File]::Move($exe, $dest)
    }
    Write-StratoPassInstallResult
} finally {
    Remove-Item -LiteralPath $stage -Recurse -Force
}
