"""Exercise the agent setup check against the executable installed from a native package."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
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
    assert not (work / "state").exists(), "preview initialized job state"
