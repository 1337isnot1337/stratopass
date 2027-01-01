"""Offline validation must never dispatch, create state or print partial plans."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


cli = Path(sys.argv[1]).resolve(strict=True)
with tempfile.TemporaryDirectory(prefix="stratopass check ") as tmp:
    root = Path(tmp).resolve()
    state = root / "state"
    marker = root / "ran"
    manifest = root / "rows.json"
    env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "PATHEXT", "COMSPEC")
           if key in os.environ}
    env.update(HOME=tmp, USERPROFILE=tmp, LOCALAPPDATA=tmp, PATH=tmp, TMPDIR=tmp, TMP=tmp, TEMP=tmp,
               STRATO_STATE=str(state), STRATO_CONFIG=str(root / "config.json"),
               STRATO_ACCOUNTS=str(root / "accounts.json"))

    def invoke(*args, code=0, action="batch"):
        p = subprocess.run([cli, action, *args], cwd=root, env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=10)
        assert p.returncode == code and not marker.exists() and not state.exists(), p.returncode
        if code:
            assert p.stderr and not p.stdout
        else:
            assert not p.stderr
        return p

    # A marker and literal preview flags after -- cover both sides of option parsing.
    row = ["--provider", "local", "--", sys.executable, "-I", "-c",
           "from pathlib import Path; Path('ran').touch()", "--check", "--dry-run"]
    manifest.write_text(json.dumps([row] * 256), encoding="utf-8")
    full = invoke(manifest, "--dry-run", "--json").stdout
    assert len(json.loads(full)) == 256
    small = invoke(manifest, "--check", "--jobs", "1").stdout
    assert small == b"planned\t256\n" and len(small) * 1000 < len(full)
    for flags in (("--check", "--json"), ("--dry-run", "--check"), ("--check", "--check"),
                  ("--jobs", "0", "--check"), ("--jobs", "--check")):
        invoke(manifest, *flags, code=125)

    # Resolve the account offline without touching its locks, quota command or transport.
    registry = Path(env["STRATO_ACCOUNTS"])
    edge = dict(provider="ssh", workspace="offline.invalid", bin=str(root / "missing-ssh.exe"))
    registry.write_text(json.dumps(dict(accounts=dict(edge=edge), quota_command=str(root / "missing-quota.exe"))),
                        encoding="utf-8")
    registry.chmod(0o600)
    remote = ["--account", "edge", "--wait-slot", "30", "--", "probe"]
    manifest.write_text(json.dumps([row, remote]), encoding="utf-8")
    assert invoke(manifest, "--check").stdout == b"planned\t2\n" and not (root / ".slots").exists()

    manifest.write_text(json.dumps([row] * 255 + [["--timeout", "0", *row]]), encoding="utf-8")
    assert b"batch entry 256" in invoke(manifest, "--check", code=125).stderr
    manifest.write_text(json.dumps([row, ["--stdin", "missing", *row]]), encoding="utf-8")
    assert b"batch entry 2" in invoke(manifest, "--check", code=125).stderr

    (root / "--check").write_text(json.dumps([row]), encoding="utf-8")
    invoke("--check", code=125)
    assert invoke("./--check", "--check").stdout == b"planned\t1\n"
    manifest.write_text(json.dumps([["--stdin", "--check", *row]]), encoding="utf-8")
    invoke(manifest, code=125)
    manifest.write_text(json.dumps([["--stdin", "./--check", *row]]), encoding="utf-8")
    assert invoke(manifest, "--jobs", "2", "--check").stdout == b"planned\t1\n"

    # An explicit dry run prevents a detached worker even if the parser regresses.
    # The file exists, so consuming the bare flag as a path would yield a plan.
    for action in ("run", "submit"):
        for option in ("--stdin", "--script", "--python"):
            invoke("--dry-run", option, "--check", *row, action=action, code=125)
        ok = invoke("--dry-run", "--json", "--stdin", "./--check", *row, action=action)
        assert json.loads(ok.stdout)["state"] == "planned"

    # The missing transport also returns 125. Check that parsing stops before
    # creating state, even without a separate dry-run flag.
    config = Path(env["STRATO_CONFIG"])
    config.write_text(json.dumps(dict(profiles=dict(edge=edge))), encoding="utf-8")
    config.chmod(0o600)
    profile = ["--profile", "edge"]
    for option in ("--cwd", "-w"):
        invoke(*profile, option, "--check", "--", "probe", action="run", code=125)
    # Resolve inputs here, even when the target cwd is remote. Keep all args after -- literal.
    args = ["", "--check", "--dry-run", "--json", "--stdin", "missing"]
    request = [*profile, "--cwd", "remote dir", "--stdin", "./--check",
               "--python", "./--check", "--", *args]
    manifest.write_text(json.dumps([row, request]), encoding="utf-8")
    assert invoke(manifest, "--check").stdout == b"planned\t2\n"
    plan = json.loads(invoke(manifest, "--dry-run", "--json").stdout)[1]
    assert plan["argc"] == len(args) and plan["python_script"]
    assert plan == json.loads(invoke("--dry-run", "--json", *request, action="submit").stdout)
