"""Offline POSIX validation of hand-written account configuration."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


cli = Path(sys.argv[1]).resolve()

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp).resolve()
    accounts = root / "accounts.json"
    profiles = root / "config.json"
    env = dict(HOME=str(root), PATH=str(root), STRATO_ACCOUNTS=str(accounts),
               STRATO_CONFIG=str(profiles), STRATO_STATE=str(root / "state"))
    tool = root / "transport"
    tool.write_text('#!/bin/sh\n: > "$HOME/executed"\nexit 1\n')
    tool.chmod(0o700)
    entry = dict(provider="ssh", bin=str(tool), workspace="builder", disabled=False)
    valid = json.dumps({"accounts": {"edge": entry}})
    dry = ["--dry-run", "--json", "--", "true"]

    def invoke(*args, code=125):
        result = subprocess.run([cli, *args], cwd=root, env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=5)
        assert result.returncode == code, result
        assert not (root / "executed").exists(), result
        return result.stdout

    def write(text, mode=0o600):
        accounts.write_text(text, encoding="utf-8")
        accounts.chmod(mode)

    # Keep the last value valid so a parser that silently overwrites keys fails.
    for text in [
        valid.replace('"accounts":', '"accounts": {}, "accounts":'),
        valid.replace('"edge":', f'"edge": {json.dumps(entry)}, "edge":'),
        valid.replace('"provider":', r'"pro\u0076ider": "ssh", "provider":'),
        json.dumps({"accounts": {"edge": entry}, "unexpected": True}),
    ]:
        write(text)
        invoke("accounts", "--json")
    for invalid in [
        dict(entry, unexpected=True),
        dict(entry, bin="./transport"),
        dict(entry, bin=str(tool) + "\0extra"),
        dict(entry, workspace="-option"),
        dict(entry, identity="z" * 64),
        dict(entry, launcher_dir=str(root)),
        dict(entry, provider="gemini", launcher_dir="."),
        dict(provider="local", bin=str(tool), disabled=False),
        *(dict(entry, disabled=value) for value in (1, "false", None)),
    ]:
        write(json.dumps({"accounts": {"edge": invalid}}))
        invoke("accounts", "--json")

    # Validate every record before a quota probe, lookup or edit, even disabled ones.
    damaged = json.dumps({"accounts": {"edge": entry, "other": dict(entry, disabled=True, typo=1)},
                          "quota_command": str(tool)})
    write(damaged)
    invoke("accounts", "--json")
    invoke("run", "--account", "edge", *dry)
    invoke("accounts", "disable", "edge")
    assert accounts.read_text() == damaged

    write(valid)
    assert json.loads(invoke("accounts", "--json", code=0))["edge"]["state"] == "ready"
    assert json.loads(invoke("run", "--account", "edge", *dry, code=0))["workspace"] == "builder"

    # The relative path resolves in cwd, and the hard link has a different name.
    env["STRATO_ACCOUNTS"] = accounts.name
    invoke("accounts", "--json")
    env["STRATO_ACCOUNTS"] = str(accounts)
    alias = root / "profile-alias.json"
    os.link(accounts, alias)
    for path in (accounts, alias):
        env["STRATO_CONFIG"] = str(path)
        invoke("accounts", "disable", "edge")
        assert accounts.samefile(alias) and accounts.read_text() == valid
    env["STRATO_CONFIG"] = str(profiles)
    alias.unlink()

    # Only the path form changes between the rejected and accepted additions.
    other = root / "other-tool"
    other.write_bytes(tool.read_bytes())
    other.chmod(0o700)
    add = ["accounts", "add", "other", "--provider", "ssh", "-w", "spare", "--bin"]
    for relative in (other.name, "./" + other.name):
        invoke(*add, relative)
        assert accounts.read_text() == valid
    invoke(*add, other, code=0)

    write(json.dumps({"accounts": {"edge": dict(entry, disabled=True)}}))
    assert json.loads(invoke("accounts", "--json", code=0))["edge"]["state"] == "disabled"
    invoke("run", "--account", "edge", *dry)

    # Omit the workspace so local cannot be rejected for the wrong reason.
    write(valid)
    profiles.write_text(json.dumps({"profiles": {"localonly": {"provider": "local"}}}))
    profiles.chmod(0o600)
    invoke("run", "--profile", "localonly", *dry)

    for mode in (0o620, 0o602):
        write(valid, mode)
        invoke("accounts", "--json")
        invoke("accounts", "disable", "edge")
        assert accounts.read_text() == valid

    # Changing ownership of a private fixture requires privilege on POSIX.
    if os.geteuid() == 0:
        write(valid)
        os.chown(accounts, 65534, -1)
        invoke("accounts", "--json")
