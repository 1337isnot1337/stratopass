# Offline Windows release checks. Never modify the supplied release files.
param([Parameter(Mandatory)][string]$ArchiveDir)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
$installer = Join-Path $PSScriptRoot '..\scripts\install.ps1'
$arch = switch ([Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString()) {
    'X64'   { 'x86_64' }
    'Arm64' { 'arm64' }
    default { throw 'Unsupported test architecture' }
}
$archive = "stratopass-windows-$arch.zip"
$root = [IO.Directory]::CreateTempSubdirectory('stratopass-install-').FullName
$release = Join-Path $root 'local release'
$prefix = Join-Path $root 'custom prefix'
$exe = Join-Path $prefix 'bin\stratopass.exe'
$savedEnv = @{}

function Invoke-InstallCheck([string]$Target, [string]$ExpectedError, [string]$PathEntry,
                             [string]$FixtureHash, [string]$Mode = 'offline',
                             [string]$OldHash = '820ac9f4f64f79d5c2a0dffbb6c3072f50703eaa49ac9c5e954ce3be6739fd6a') {
    $output = pwsh -NoProfile -NonInteractive -Command {
        param($Path, $Source, $Destination, $Entry, $SampleHash, $Mode, $OldHash)
        function Invoke-WebRequest {
            param([switch]$UseBasicParsing, [string]$Uri, [string]$OutFile, [int]$TimeoutSec)
            if ($Mode -ne 'download') { throw 'Unexpected download' }
            $name = [IO.Path]::GetFileName($OutFile)
            if ($Uri -cne "https://github.com/1337isnot1337/stratopass/releases/download/v0.3.38/$name") {
                throw "Unexpected URL $Uri"
            }
            [IO.File]::Copy((Join-Path $Source $name), $OutFile)
        }
        if ($SampleHash) {
            # Simulate only the old executable's digest, never the release archive or new exe.
            function Get-FileHash {
                param([string]$LiteralPath, [IO.Stream]$InputStream, [string]$Algorithm)
                $actual = Microsoft.PowerShell.Utility\Get-FileHash @PSBoundParameters
                if ($actual.Hash -eq $SampleHash) {
                    return [pscustomobject]@{Hash = $OldHash}
                }
                return $actual
            }
        }
        try {
            if ($Entry) { $env:PATH += ";$Entry" }
            $before = $env:PATH
            if ($Mode -eq 'offline') { & $Path -From $Source -Prefix $Destination }
            else { & $Path -Prefix $Destination }
            if ($env:PATH -cne $before) { throw 'Installer changed PATH' }
        } catch {
            Write-Output $_.Exception.Message
            exit 1
        }
    } -Args $installer, $release, $Target, $PathEntry, $FixtureHash, $Mode, $OldHash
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
    $otherArch = if ($arch -eq 'arm64') { 'x86_64' } else { 'arm64' }
    $others += ('0' * 64) + "  stratopass-windows-$otherArch.zip"
    [IO.File]::WriteAllLines($sums, [string[]]($others + "$digest *$archive"))
    # Check the PE machine field, since ARM64 Windows can also launch x64 programs.
    # Deny writes and replacement throughout the identical reinstall.
    $reader = [IO.BinaryReader]::new([IO.File]::OpenRead($exe))
    try {
        $reader.BaseStream.Position = 0x3c
        $pe = $reader.ReadInt32()
        $reader.BaseStream.Position = $pe + 4
        $machine = if ($arch -eq 'arm64') { 0xaa64 } else { 0x8664 }
        if ($reader.ReadUInt16() -ne $machine) { throw "Expected native $arch executable" }
        $messages = Invoke-InstallCheck $prefix -PathEntry '  "%LOCALAPPDATA%/CUSTOM PREFIX/BIN/"  '
    } finally { $reader.Dispose() }
    if ($messages -contains $hint) { throw 'Redundant PATH hint for equivalent directory' }
    if ((Get-FileHash -LiteralPath $exe).Hash -ne $hash) { throw 'Reinstall changed the executable' }
    $reported = @(& $exe --version)
    if ($LASTEXITCODE -ne 0 -or $reported.Count -ne 1 -or $reported[0] -cne 'stratopass 0.3.38') {
        throw "Unexpected installed version. Got $reported"
    }

    & python.exe -I (Join-Path $PSScriptRoot 'fixtures/installed_smoke.py') $exe (Join-Path $PSHOME 'pwsh.exe')
    if ($LASTEXITCODE -ne 0) { throw 'Installed setup check failed' }

    # Exercise the PowerShell binary input example offline with the installed executable.
    $file = Join-Path $root 'sample data.bin'
    [IO.File]::WriteAllBytes($file, [byte[]](0, 255, 13, 10, 26, 128))
    $expected = (Get-FileHash -LiteralPath $file -Algorithm SHA256 -ErrorAction Stop).Hash
    $digestCode = 'import hashlib, sys; print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest())'
    $actual = & $exe run --provider local --stdin $file -- python.exe -I -c $digestCode
    if ($LASTEXITCODE -ne 0 -or $actual -ne $expected) { throw 'Binary input check failed' }

    [IO.File]::WriteAllText($exe, 'unrelated executable')
    Invoke-InstallCheck $prefix 'Refusing to replace'
    if ([IO.File]::ReadAllText($exe) -cne 'unrelated executable') { throw 'Existing file was changed' }

    # The same non-executable bytes now stand in for the pinned v0.2.0 x64 release.
    $fixture = (Get-FileHash -LiteralPath $exe).Hash
    $busy = [IO.File]::OpenRead($exe)
    try {
        Invoke-InstallCheck $prefix -FixtureHash $fixture -ExpectedError 'Cannot upgrade'
    } finally { $busy.Dispose() }
    if ((Get-FileHash -LiteralPath $exe).Hash -ne $fixture) { throw 'Failed upgrade changed the old file' }
    $null = Invoke-InstallCheck $prefix -FixtureHash $fixture
    if ((Get-FileHash -LiteralPath $exe).Hash -ne $hash) { throw 'Upgrade did not install the new release' }
    if (Get-ChildItem -LiteralPath $bin -Filter '.stratopass-*' -Force) { throw 'Left a staging directory' }

    # Each native release is recognized only on its original architecture.
    $priorReleases = [ordered]@{
        '0.3.0' = @{
            'x86_64' = '8a28fc058e34fcbcc426a8e76727d420e1768272012bffa0343a92a2042dc77c'
            'arm64' = '26d8b399df6c4da6f1fe7ed1910df1f2ede596bd653b5e6695de01917596c9d0'
        }
        '0.3.1' = @{
            'x86_64' = '0c99d2b710a21bd475e73b52f2b6c43c230e1af108019ebeaed1b1d49747cea5'
            'arm64' = '6d1fba440dcc053fc7a2c6361b7795dd618bb4c2e466c273c4f00497388129b0'
        }
        '0.3.3' = @{
            'x86_64' = '9dd50a8086d5be0a6b696b2da61f64ac854c59aee366fd809a164b09e194157a'
            'arm64' = '23235abf2f92c09c00e0ac800959cc57c23424c4a50066b98aac552d7255af7e'
        }
        '0.3.4' = @{
            'x86_64' = '28beac2ab497c943280960a3200a9d74b87d79b269cececf17b58d74e63b0278'
            'arm64' = '55fefd45d492ecfcc77f78bfdbe1a0f8c9455230b1eb60ab6ab66bb80badd68b'
        }
        '0.3.5' = @{
            'x86_64' = 'ee30b485cb2f310601d92d92f48cc041a4e126163c6ec3364faf49c9f6378af0'
            'arm64' = '0332a006980221979e5f9ecb9b48a414a1b6cad1f8efe09b77471522e12bca3f'
        }
        '0.3.6' = @{
            'x86_64' = '31f9ad40c6c5c523d90685d6898c69ea6c647fa82fe1eca31dd22bc573bbb190'
            'arm64' = '59d9025d8ae9a58196ee9d6d81ad1e2ca144d975ed88ed3bd846598613feec66'
        }
        '0.3.7' = @{
            'x86_64' = '5b3a806086b8ef7856dfacce7bd24181461919a5d1f4e34fb22dee76877b9c83'
            'arm64' = 'd0815ab5e2d7ac69814bdbc9c01793006b960e1f12949132ea97476bc56819bf'
        }
        '0.3.8' = @{
            'x86_64' = '5e691991224334792a0162e9b290cfa8ccc224075001cc9c6cee90ff151b0f80'
            'arm64' = '5ba9b284c76ead9c18ea987db0426e5b9af87ee00599ba3988fb5447508e47e7'
        }
        '0.3.9' = @{
            'x86_64' = 'c8bf592cd114b59ff8c75864620dfb51bb0f6455941008b37d4318863411b3c9'
            'arm64' = 'b897d2deac8d67261b62adca6eb01fa6753b7ae1de5f958963ed55838dac1af3'
        }
        '0.3.10' = @{
            'x86_64' = 'd841cdacd97f297cc9f7dcf8bcb00f6b2875d055e86f5e66e65d961c39b8783d'
            'arm64' = 'd7d9ff20d90ff9c34b0afd56ae5088255a52ee663cfb024049cd44695d1a8c48'
        }
        '0.3.11' = @{
            'x86_64' = '23f2455389d51ebd0fb8af8610a1875ef44c04482043009042bb74f556ce58ca'
            'arm64' = '4b26ad099c2c1f5c25ee6e6644511eabf014de6bd54e19b268680dbed7f0e0f4'
        }
        '0.3.12' = @{
            'x86_64' = 'c6ecd94441a3f457e0bfa8f06c810ae45ffae3383267d59df031128b0a15b65e'
            'arm64' = '10a956c8f21716837739e52007a1c6f2c277c6e39df6ec4e8555ef7fa399e805'
        }
        '0.3.14' = @{
            'x86_64' = 'c3cd0e4a3afdcea5f794f6f95617a2027c5f478753a34980e66313db3678b2fb'
            'arm64' = '656ccc98c20a567a8e8248df90de973433483b89b405274f8754963dc9c210e1'
        }
        '0.3.15' = @{
            'x86_64' = '74294f340f96a69bbf041f63cad7265b6e723b38c73b5ff3bc247415ce9217b6'
            'arm64' = '933700905d6f74f2622e3826093f7e134640497bd1919ddc6d4402b232fb942c'
        }
        '0.3.16' = @{
            'x86_64' = 'b1e949c2f21af4e886f325424a26c72dadd6623e85f9b009eba7f026e974987f'
            'arm64' = 'bd230f70b5fc59b0001a561b8b21fdd8fc8ad7ce234fe19203a28064d6ba7804'
        }
        '0.3.17' = @{
            'x86_64' = 'f7c2aadfbb3684782f4e7aef0ae6bc461a25b8e37a3a57383a22b687bf21c6d5'
            'arm64' = '1d9473ea4394019e803b30a3ab5c7c82d48adefbf2d776d399c3a6e3716309a3'
        }
        '0.3.18' = @{
            'x86_64' = '329df182195126e20babcfd1338ae9d951d2c752f777decc7c7410c928e1ca31'
            'arm64' = '0372396fcdbfa6fd5643b877c22eda383363e3b91ef05cd02667f81735065180'
        }
        '0.3.19' = @{
            'x86_64' = '33ab8d5b03892416598e70cd3262e7b2507ec38bae5910031776f72500d293a8'
            'arm64' = 'd306cc6ca604723517e4c3917d385664204ab264279bd9227bf73f46c5a0e3eb'
        }
        '0.3.20' = @{
            'x86_64' = 'e3dbd627d6331187a86d59fec8b432822b1acd0328c407902b75cb4d2984a685'
            'arm64' = '39d84466f74bfc5f56d7da6c1df542a38edf072f4b68fd36ed8172e588ebf086'
        }
        '0.3.21' = @{
            'x86_64' = 'be9eb4076f7782092a4ea1295e32d1bbad573afbfd3385d408c0646cb017c99b'
            'arm64' = 'b7bb5abf1e315b5cc8447741904b733cdd1bf06dbc9a390d5cb4fcd53695b70b'
        }
        '0.3.22' = @{
            'x86_64' = '7148e88a2c4572f0165e4c007bf446fc2d8859bdb352c696e859caf6e5c4dc18'
            'arm64' = '57a770d716fac0c3b7e8b705904b45ecb20879270adda6dd4b8ca9841615b66a'
        }
        '0.3.23' = @{
            'x86_64' = 'c4ac27e46d2cee3718651ca5a160e0cdea6cba4031a026a6b6f605af0a914b27'
            'arm64' = 'a444ba11e04098acad1ed4ec0f2be1629cac6e2868b7ba265b27782dfbb6d6e7'
        }
        '0.3.24' = @{
            'x86_64' = '985204ecfbe755494d7cc0275043d04b34b50c4aeca105367f455fc4c4074c23'
            'arm64' = 'f2b7badaed73b19cbe4fd76d158d5c7baf9bbefe86617d5cd81f472b1e0c61e2'
        }
        '0.3.25' = @{
            'x86_64' = '18ed0c34d4e59a76e35b5047c61a5caba12f4bc3c0747ccd88e103366060c062'
            'arm64' = '98220318cecb4a9533e9c64f5f00fcf4c52d9d246476081a74409859d2819e9d'
        }
        '0.3.26' = @{
            'x86_64' = '90c748d31d60481637d6e620a3e99d6f1e3003b8d3f2edd74c43347e5bc24dd5'
            'arm64' = 'f8b65d0ec5dad6bbdeed876147250fb116d7c15dc1f55c9e8a7380ec08d7af97'
        }
        '0.3.27' = @{
            'x86_64' = 'd47ca153e44b775981c509962d1b7060a3e9a074b089aa52fd17211f235d6045'
            'arm64' = 'b3d366ed5e85a0e40024dd628366ba42129b3202de54c2cee6c013b55ecdd26a'
        }
        '0.3.28' = @{
            'x86_64' = 'a34f36a499477ca72abcde1f6fe00948716535569255a8d3ca5da50b157c5ac2'
            'arm64' = '48432faa3be02032c7925949210b8c4ecd9ea97f0ab1588b799206843abac771'
        }
        '0.3.29' = @{
            'x86_64' = '514e085725de512ea0d85b79f7936c2830a40a40df37e9b4e47f831f09cec223'
            'arm64' = 'a07a164a958106fe6e34ee84383d542dba8d3d3cbab127f8faaa2f59de544fc6'
        }
        '0.3.30' = @{
            'x86_64' = '81bb9e2b02fec3f7e41afcbe0623d2aeebb786502f7953599365ad8f744a4ccc'
            'arm64' = '66f40d8fa2f8f3dc8512c990a4e18be2cab51b1bdec0bf7989283dc3f914b741'
        }
        '0.3.31' = @{
            'x86_64' = '9e43aeb3249c1ca4b719eb8001ddfe3161d8704c303471737d55f038ab1a973e'
            'arm64' = 'b381ea488a01cbc7d977bbd61ad2b3cc478d0489d9af200ed292946ebd6db47f'
        }
        '0.3.32' = @{
            'x86_64' = '0d1a471c5f5e8d2e4feee992515d701e515da515809571795437833b78f2bce4'
            'arm64' = 'd07642f2381fd21da714327a6d9ad4ea41f9dd977df6a77ac051ae7fdb5138dc'
        }
        '0.3.33' = @{
            'x86_64' = 'd543463f42d641178ab609dfb6d7281ff12a11584071ca19f7f02be96567a9f3'
            'arm64' = '7a56e84ff5a8fa1f087bc8c054bba88a88f94c2b14691cba021ed87b94f202b0'
        }
        '0.3.34' = @{
            'x86_64' = '3558c8c664163276b7b9e5c042f0b53c03e4d640f6d73dc23d43fcd4585d4631'
            'arm64' = '1d4dce8d8779967d206cee22d0727b4c6920d0cdafdd8dc2196244212a6e6bcf'
        }
        '0.3.35' = @{
            'x86_64' = '3be2ef8e49bed4873a530d21e858d4d979b7bfec04643b7f6b80df5ad5b65c30'
            'arm64' = 'f63b966872e7ab27c7695adc52c1322c616b1b92bad6f8140056ccd202fb42b6'
        }
        '0.3.36' = @{
            'x86_64' = '858f91bb5ee1ee3da72fdea08b411e5e8ce1d702956687f4b819298d58210add'
            'arm64' = '18c292a93b26a3fad0cea2d03302527c38e5d7528fc3fb9be2ccbd1e3ecf2052'
        }
        '0.3.37' = @{
            'x86_64' = '065414ae4be3a88dab7d5f17f321c9789fbcd758cdf38a44dbb82a8b78983b91'
            'arm64' = '7c763ffde2269cd9c715eba3a7bed37069f2c8f6e77835cd189f23d9c47fa932'
        }
    }
    foreach ($version in $priorReleases.Keys) {
        $prior = $priorReleases[$version]
        [IO.File]::WriteAllText($exe, 'unrelated executable')
        Invoke-InstallCheck $prefix 'Refusing to replace' -FixtureHash $fixture -OldHash $prior[$otherArch]
        if ((Get-FileHash -LiteralPath $exe).Hash -ne $fixture) { throw "Changed v$version $otherArch executable" }
        $null = Invoke-InstallCheck $prefix -FixtureHash $fixture -OldHash $prior[$arch]
        if ((Get-FileHash -LiteralPath $exe).Hash -ne $hash) { throw "v$version $arch upgrade failed" }
    }

    # Offline sources must not prime the verified-download cache.
    Invoke-InstallCheck $prefix 'Unexpected download' -Mode cached

    # A verified download of the same bytes must repair the missing receipt.
    $null = Invoke-InstallCheck $prefix -Mode download
    $messages = Invoke-InstallCheck $prefix -Mode cached
    if ($messages -notcontains "Installed $($reported[0]) at $exe") { throw 'Missing repaired cache install result' }
    if ((Get-FileHash -LiteralPath $exe).Hash -ne $hash) { throw 'Cache repair changed the executable' }

    $online = Join-Path $root 'downloaded'
    $onlineExe = Join-Path $online 'bin\stratopass.exe'
    $null = Invoke-InstallCheck $online -Mode download
    $messages = Invoke-InstallCheck $online -Mode cached
    if ($messages -notcontains "Installed stratopass 0.3.38 at $onlineExe") { throw 'Missing cached install result' }
    if ((Get-FileHash -LiteralPath $onlineExe).Hash -ne $hash) { throw 'Cached installation changed' }

    # Even the correct plaintext hash cannot substitute for the protected receipt.
    $receipt = $onlineExe + ':StratoPass.Verified'
    $verified = [IO.File]::ReadAllBytes($receipt)
    [IO.File]::WriteAllText($receipt, $hash)
    Invoke-InstallCheck $online 'Unexpected download' -Mode cached
    [IO.File]::WriteAllBytes($receipt, $verified)

    # Junctions need no symlink privilege. Include a dangling prefix as well
    # as live links at both remaining installation boundaries.
    $linked = Join-Path $root 'linked prefix'
    $redirect = Join-Path $root 'redirect'
    foreach ($link in $linked, (Join-Path $linked 'bin'), (Join-Path $linked 'bin\stratopass.exe')) {
        $null = [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($link))
        $null = [IO.Directory]::CreateDirectory($redirect)
        $null = New-Item -ItemType Junction -Path $link -Target $redirect
        try {
            if ($link -eq $linked) {
                Invoke-InstallCheck (Join-Path $linked 'nested') 'Refusing a link at'
                [IO.Directory]::Delete($redirect)
            }
            Invoke-InstallCheck $linked 'Refusing a link at'
        } finally {
            [IO.Directory]::Delete($link)
        }
    }
    if (Get-ChildItem -LiteralPath $redirect -Force) { throw 'Wrote through a junction' }
    $null = [IO.Directory]::CreateDirectory((Join-Path $linked 'bin\stratopass.exe'))
    Invoke-InstallCheck $linked 'Refusing to replace'

    $bad = Join-Path $root 'bad checksum'
    [IO.File]::AppendAllText($sums, "$digest  $archive`n")
    Invoke-InstallCheck $bad 'Expected one checksum'
    [IO.File]::WriteAllLines($sums, [string[]]$others)
    Invoke-InstallCheck $bad 'Expected one checksum'
    [IO.File]::WriteAllText($sums, ('0' * 64) + "  $archive`n")
    Invoke-InstallCheck $bad 'SHA-256 mismatch'
    if (Test-Path -LiteralPath (Join-Path $bad 'bin\stratopass.exe')) { throw 'Installed unverified file' }
    # Explicit sources always get checked, even for an already verified installation.
    Invoke-InstallCheck $online 'SHA-256 mismatch'
    [IO.File]::WriteAllLines($sums, [string[]]("$digest  $archive"))
    [IO.File]::AppendAllText($onlineExe, 'changed')
    $changed = (Get-FileHash -LiteralPath $onlineExe).Hash
    Invoke-InstallCheck $online 'Refusing to replace' -Mode download
    if ((Get-FileHash -LiteralPath $onlineExe).Hash -ne $changed) { throw 'Replaced a modified executable' }
} finally {
    foreach ($key in $savedEnv.Keys) {
        [Environment]::SetEnvironmentVariable($key, $savedEnv[$key])
    }
    Remove-Item -LiteralPath $root -Recurse -Force
}
exit 0
