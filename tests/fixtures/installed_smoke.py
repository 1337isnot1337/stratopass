"""Exercise the agent setup check against the executable installed from a native package."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


exe = Path(sys.argv[1]).resolve(strict=True)
guide = (Path(__file__).resolve().parents[2] / "llms.txt").read_text(encoding="utf-8")
[version] = set(re.findall(r"`(stratopass \d+\.\d+\.\d+)`", guide))
# Keep the offline substitution fixed. Never execute text from the guide.
preview = "run -w ALIAS --timeout 30 --dry-run --json -- printf stratopass-ok"
assert "stratopass " + preview.replace("-w ALIAS", "--account NAME") in guide.splitlines()

with tempfile.TemporaryDirectory(prefix="setup smoke ") as tmp:
    work = Path(tmp)
    old_bin = work / "old bin"
    old_bin.mkdir()
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT") if k in os.environ}
    env.update(HOME=tmp, USERPROFILE=tmp, LOCALAPPDATA=tmp, APPDATA=tmp, TEMP=tmp, TMP=tmp,
               PATH=str(old_bin), VERIFIED_EXE=str(exe), STRATO_STATE=str(work / "state"),
               POWERSHELL_TELEMETRY_OPTOUT="1", POWERSHELL_UPDATECHECK="Off")
    if os.name == "nt":
        (old_bin / "stratopass.cmd").write_bytes(b"@echo stratopass 0.0.0\r\n")
        shell = [shutil.which("pwsh.exe"), "-NoProfile", "-NonInteractive", "-Command"]
        command = ("$ErrorActionPreference='Stop'; stratopass --version; $exe=$env:VERIFIED_EXE; "
                   "& $exe --version; if ($LASTEXITCODE) { exit $LASTEXITCODE }; "
                   "& $exe " + preview + "; exit $LASTEXITCODE")
    else:
        stale = old_bin / "stratopass"
        stale.write_bytes(b"#!/bin/sh\necho stratopass 0.0.0\n")
        stale.chmod(0o700)
        shell = ["/bin/bash", "--noprofile", "--norc", "-c"]
        command = 'set -eu; stratopass --version; exe=$VERIFIED_EXE; "$exe" --version; "$exe" ' + preview

    redirected = work / "redirected input"
    redirected.write_bytes(b"next command\r\n\x1a\0\xff")
    with redirected.open("rb", buffering=0) as source:
        result = subprocess.run([*shell, command], cwd=work, env=env, stdin=source,
                                capture_output=True, timeout=30, check=True)
        assert source.tell() == 0, "setup consumed redirected input"
    assert not result.stderr, result.stderr
    old, current, plan = result.stdout.decode("utf-8").splitlines()
    assert old == "stratopass 0.0.0" and current == version, (old, current)
    row = json.loads(plan)
    assert (row["state"], row["provider"], row["workspace"], row["timeout"], row["argc"]) == (
        "planned", "codex", "ALIAS", 30, 2), row
    assert not (work / "state").exists(), "preview initialized job state"
