"""Exercise the agent setup check against the executable installed from a native package."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile


exe = Path(sys.argv[1]).resolve(strict=True)
repo = Path(__file__).resolve().parents[2]
guide = (repo / "llms.txt").read_text(encoding="utf-8")
[version] = set(re.findall(r"`(stratopass \d+\.\d+\.\d+)`", guide))
# Keep the offline substitution fixed. Never execute text from the guide.
preview = "run -w ALIAS --timeout 30 --dry-run --json -- printf stratopass-ok"
assert "stratopass " + preview.replace("-w ALIAS", "--account NAME") in guide.splitlines()

with tempfile.TemporaryDirectory(prefix="setup smoke ") as tmp:
    work = Path(tmp)
    old_bin = work / "old bin"
    old_bin.mkdir()
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "COMSPEC") if k in os.environ}
    env.update(HOME=tmp, USERPROFILE=tmp, LOCALAPPDATA=tmp, APPDATA=tmp, TEMP=tmp, TMP=tmp,
               PATH=str(old_bin), VERIFIED_EXE=str(exe), STRATO_STATE=str(work / "state"),
               POWERSHELL_TELEMETRY_OPTOUT="1", POWERSHELL_UPDATECHECK="Off")
    if os.name == "nt":
        # Resolve the PATH decoy without launching cmd.exe. Use the installer's own PowerShell.
        env["PATHEXT"] = ".EXE;.CMD"
        stale = old_bin / "stratopass.cmd"
        stale.write_bytes(b"@exit /b 99\r\n")
        shell = [Path(sys.argv[2]).resolve(strict=True), "-NoProfile", "-NonInteractive", "-Command"]
        command = ("$ErrorActionPreference='Stop'; (Get-Command stratopass -CommandType Application).Path; "
                   "$exe=$env:VERIFIED_EXE; "
                   "& $exe --version; if ($LASTEXITCODE) { exit $LASTEXITCODE }; "
                   "& $exe " + preview + "; exit $LASTEXITCODE")
    else:
        stale = old_bin / "stratopass"
        stale.write_bytes(b"#!/bin/sh\necho stratopass 0.0.0\n")
        stale.chmod(0o700)
        shell = ["/bin/bash", "--noprofile", "--norc", "-c"]
        command = 'set -eu; stratopass --version; exe=$VERIFIED_EXE; "$exe" --version; "$exe" ' + preview

    # Run only fixed checksum commands. The guide and installer are data here.
    name = "install.ps1" if os.name == "nt" else "install.sh"
    payload = (repo / "scripts" / name).read_bytes()
    if os.name == "nt":
        payload = payload.replace(b"\r\n", b"\n")  # Undo checkout CRLF for the raw download.
    digest = hashlib.sha256(payload).hexdigest()
    if os.name == "nt":
        verify = (f"$expected = '{digest}'\n"
                  r"if ((Get-FileHash -Algorithm SHA256 .\install.ps1).Hash -ne $expected) "
                  "{ throw 'Installer checksum mismatch' }")
        invoke = r"& .\install.ps1"
    else:
        verify = (f"expected={digest}\n"
                  "if command -v sha256sum >/dev/null; then actual=$(sha256sum < install.sh); "
                  "else actual=$(shasum -a 256 < install.sh); fi\n"
                  '[[ ${actual%% *} == "$expected" ]] || exit 1')
        invoke = "bash install.sh"
    assert guide.splitlines().count(invoke) == 1
    assert f"\n{verify}\n{invoke}\n```" in guide, f"Check the {name} digest and verification order"
    # A second download to the same path must not inherit the previous match.
    verify_env = env if os.name == "nt" else dict(env, PATH=os.defpath)
    for data, code in ((payload, 0), (payload + b"\n", 1)):
        (work / name).write_bytes(data)
        check = subprocess.run([*shell, verify], cwd=work, env=verify_env,
                               stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
        assert check.returncode == code, check

    if sys.platform == "linux":
        # Match the entire Bash block, then run only the fixed equivalent against local fixtures.
        project = "1337isnot1337/stratopass"
        tag = "v" + version.split()[1]
        raw = f"https://raw.githubusercontent.com/{project}/{tag}/scripts/install.sh"
        release = f"https://github.com/{project}/releases/download/{tag}"
        bootstrap = ("set -euo pipefail\ncurl -q -fsSL --proto '=https' --proto-redir '=https' "
                     f"-o install.sh {raw}\n{verify}\n{invoke}\n")
        assert re.findall(r"(?ms)^```bash\n(.*?)^```$", guide) == [bootstrap], "Bash bootstrap drift"

        arch = {"x86_64": "x86_64", "aarch64": "arm64", "arm64": "arm64"}[os.uname().machine]
        archive = f"stratopass-linux-{arch}.tar.gz"
        fixtures = work / "release"
        fixtures.mkdir()
        with tarfile.open(fixtures / archive, "w:gz") as package:
            package.add(exe, arcname="bin/stratopass")
        checksum = hashlib.sha256((fixtures / archive).read_bytes()).hexdigest()

        # Only the shim can resolve as curl. Reject unexpected URLs and output paths.
        tools = work / "tools"
        tools.mkdir()
        for tool in "bash uname mkdir stat mktemp rm sha256sum tar gzip chmod ln mv cmp cp".split():
            (tools / tool).symlink_to(shutil.which(tool, path=os.defpath))
        curl = tools / "curl"
        curl.write_text(r'''#!/bin/bash
set -euo pipefail
[[ $1 == -q && $2 == -fsSL && $3 == --proto && $4 == '=https' && $5 == --proto-redir && $6 == '=https' ]]
shift 6
if [[ $1 == --connect-timeout ]]; then
    [[ $3 == --max-time && $5 == --retry ]]
    shift 6
fi
[[ $# == 3 && $1 == -o ]]
file=${2##*/}
case "$file" in
    install.sh) [[ $2 == install.sh && $3 == "$RAW" ]] ;;
    SHA256SUMS|"$ARCHIVE") [[ $2 == "$HOME/.local/bin/.stratopass."*/"$file" && $3 == "$BASE/$file" ]] ;;
    *) exit 91 ;;
esac
printf '%s\n' "$file" >> "$TRACE"
cp -- "$FIXTURES/$file" "$2"
if [[ $file == install.sh && $CASE == failed-download ]]; then exit 22; fi
''', encoding="utf-8")
        curl.chmod(0o700)

        for case in ("failed-download", "bad-script", "bad-archive", "valid"):
            run = work / case
            home = run / "home"
            home.mkdir(parents=True)
            trace = run / "requests"
            (fixtures / name).write_bytes(b': > "$HOME/ran"\n' if case == "bad-script" else payload)
            expected = "0" * 64 if case == "bad-archive" else checksum
            (fixtures / "SHA256SUMS").write_text(f"{expected}  {archive}\n", encoding="ascii")
            clean = dict(HOME=str(home), TMPDIR=str(run), PATH=str(tools), CASE=case, TRACE=str(trace),
                         RAW=raw, BASE=release, ARCHIVE=archive, FIXTURES=str(fixtures))
            result = subprocess.run([*shell, bootstrap], cwd=run, env=clean, stdin=subprocess.DEVNULL,
                                    capture_output=True, timeout=30)
            requests = trace.read_text().splitlines()
            dest = home / ".local/bin/stratopass"
            if case in ("failed-download", "bad-script"):
                assert result.returncode == (22 if case == "failed-download" else 1), result
                assert requests == [name] and not list(home.iterdir()), result
                continue
            assert requests == [name, "SHA256SUMS", archive], result
            if case == "bad-archive":
                assert result.returncode == 1 and b"SHA-256 mismatch" in result.stderr, result
                assert not list(dest.parent.iterdir()), result
            else:
                assert result.returncode == 0 and not result.stderr, result
                assert os.access(dest, os.X_OK) and dest.read_bytes() == exe.read_bytes(), result

                # A repeat still fetches the pinned installer and manifest.
                # A local receipt alone cannot authenticate the installed bytes.
                record = f"# {hashlib.sha256(exe.read_bytes()).hexdigest()}  {archive}/bin/stratopass\n"
                (fixtures / "SHA256SUMS").write_text(f"{checksum}  {archive}\n" + record, encoding="ascii")
                for changed in (False, True):
                    if changed:
                        dest.write_bytes(b"changed local copy")
                    original = dest.read_bytes()
                    trace.write_bytes(b"")
                    again = subprocess.run([*shell, bootstrap], cwd=run, env=clean, stdin=subprocess.DEVNULL,
                                           capture_output=True, timeout=30)
                    assert trace.read_text().splitlines() == [name, "SHA256SUMS"], again
                    assert again.returncode == int(changed), again
                    assert dest.read_bytes() == original
                    if changed:
                        assert b"SHA-256 mismatch for bin/stratopass" in again.stderr, again

    redirected = work / "redirected input"
    redirected.write_bytes(b"next command\r\n\x1a\0\xff")
    options = dict(cwd=work, env=env, capture_output=True, timeout=30, check=True)
    with redirected.open("rb", buffering=0) as source:
        shell_input = source
        if os.name == "nt":
            # Give the native preview the file directly so PowerShell cannot buffer or replace its stdin.
            direct = subprocess.run([exe, *preview.split()], stdin=source, **options)
            shell_input = subprocess.DEVNULL
        result = subprocess.run([*shell, command], stdin=shell_input, **options)
        assert source.tell() == 0, "setup consumed redirected input"
    assert not result.stderr, result.stderr
    old, current, plan = result.stdout.decode("utf-8").splitlines()
    assert current == version, current
    row = json.loads(plan)
    if os.name == "nt":
        assert Path(old) == stale, old
        assert not direct.stderr and json.loads(direct.stdout) == row, direct
    else:
        assert old == "stratopass 0.0.0", old
    assert (row["state"], row["provider"], row["workspace"], row["timeout"], row["argc"]) == (
        "planned", "codex", "ALIAS", 30, 2), row
    # An installed binary can validate multiple snapshots with no remote tools.
    empty = work / "empty input"
    empty.touch()
    files = subprocess.run([exe, "run", "-w", "ALIAS", "--dry-run", "--json",
                            "--file", redirected.name, "--file", empty.name, "--", "make", "test"],
                           stdin=subprocess.DEVNULL, **options)
    assert not files.stderr and b"redirected" not in files.stdout and b"empty input" not in files.stdout
    plan = json.loads(files.stdout)
    assert (plan["state"], plan["files"], plan["argc"]) == ("planned", 2, 2)
    assert not (work / "state").exists(), "preview initialized job state"
