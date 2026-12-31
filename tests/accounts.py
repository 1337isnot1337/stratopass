"""Offline account inventory and dry-run selection on Linux, macOS and Windows."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


cli = Path(sys.argv[1]).resolve(strict=True)

with tempfile.TemporaryDirectory(prefix="stratopass accounts ") as tmp:
    root = Path(tmp).resolve()
    accounts = root / "accounts.json"
    state = root / "job state"
    config = root / "config.json"
    runtime = ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH")
    env = {key: os.environ[key] for key in runtime if key in os.environ}
    env.update(HOME=str(root), USERPROFILE=str(root), APPDATA=str(root), LOCALAPPDATA=str(root),
               TEMP=str(root), TMP=str(root), TMPDIR=str(root), PATH=str(root),
               STRATO_ACCOUNTS=str(accounts), STRATO_CONFIG=str(config), STRATO_STATE=str(state))

    def invoke(*args, code=0):
        result = subprocess.run([cli, *args], cwd=root, env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=10)
        assert result.returncode == code, result
        return result.stdout

    def inventory(**expected):
        rows = json.loads(invoke("accounts", "--json"))
        assert {name: row["state"] for name, row in rows.items()} == expected, rows

    # A valid profile ensures the conflict test cannot pass just because it is missing.
    profile = {"provider": "ssh", "workspace": "profile-host", "bin": sys.executable}
    config.write_text(json.dumps({"profiles": {"ci": profile}}), encoding="utf-8")
    config.chmod(0o600)
    dry = ["--dry-run", "--json", "--", "echo", "offline"]
    assert json.loads(invoke("run", "--profile", "ci", *dry))["workspace"] == "profile-host"

    # Only the explicit executable exists. No system SSH client is on the test PATH.
    invoke("accounts", "add", "builder", "--provider", "ssh", "-w", "target-host",
           "--bin", sys.executable)
    assert accounts.is_file()
    invoke("accounts", "add", "spare", "--provider", "ssh", "-w", "spare-host")
    inventory(builder="ready", spare="unavailable")
    brief = invoke("accounts", "--brief")
    assert b"builder" in brief and b"spare" in brief, brief

    selected = ["run", "--account", "builder"]
    for option, value in (("--provider", "ssh"), ("--profile", "ci"), ("-w", "other-host")):
        invoke(*selected, option, value, *dry, code=125)

    invoke("accounts", "disable", "builder")
    inventory(builder="disabled", spare="unavailable")
    invoke(*selected, *dry, code=125)
    invoke("accounts", "enable", "builder")
    inventory(builder="ready", spare="unavailable")
    plan = json.loads(invoke(*selected, *dry))
    assert (plan["account"], plan["provider"], plan["workspace"], plan["state"]) == (
        "builder", "ssh", "target-host", "planned"), plan

    invoke("accounts", "remove", "builder")
    inventory(spare="unavailable")
    invoke(*selected, *dry, code=125)
    invoke("accounts", "remove", "spare")
    inventory()
    assert not list(state.rglob("meta.json"))
