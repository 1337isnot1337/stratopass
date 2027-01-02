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
    accounts = root / "custom.json"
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
        assert b"private-canary" not in result.stdout + result.stderr, result
        return result.stdout

    def inventory(**expected):
        rows = json.loads(invoke("accounts", "--json"))
        assert {name: row["state"] for name, row in rows.items()} == expected, rows
        return rows

    # A valid profile ensures the conflict test cannot pass just because it is missing.
    profile = {"provider": "ssh", "workspace": "profile-host", "bin": sys.executable}
    config.write_text(json.dumps({"profiles": {"ci": profile}}), encoding="utf-8")
    config.chmod(0o600)
    dry = ["--dry-run", "--json", "--", "echo", "offline"]

    # Register an existing profile's target twice using the default sibling registry.
    del env["STRATO_ACCOUNTS"]
    registry = config.with_name("accounts.json")
    original = config.read_bytes()
    preview = ["--timeout", "30", "--dry-run", "--json", "--", "printf", "stratopass-ok"]
    legacy = json.loads(invoke("run", "--profile", "ci", *preview))
    assert legacy["workspace"] == "profile-host"
    add = ["accounts", "add", "ci"]
    target = ["--provider", "ssh", "-w", "profile-host"]
    binary = ["--bin", sys.executable]
    for options in ([*target, *binary], [*binary, "--workspace", "profile-host", "--provider", "ssh"]):
        invoke(*add, *options)
        assert json.loads(registry.read_bytes()) == {"accounts": {"ci": profile}}
        assert invoke("accounts", "--brief").splitlines() == [b"ci\tssh\tready\tquota unchecked"]
        plan = json.loads(invoke("run", "--account", "ci", "--wait-slot", "30", *preview))
        assert plan == dict(legacy, account="ci", wait_slot=30), plan
        assert config.read_bytes() == original

    # A simultaneous inventory is compatible with this reader. A dispatch
    # must still claim the slot exclusively, even with no quota adapter.
    with (root / ".slots" / "ci.lock").open("r+b") as reader:
        if os.name != "nt":
            import fcntl
            fcntl.flock(reader, fcntl.LOCK_SH | fcntl.LOCK_NB)
        inventory(ci="ready")
        env["STRATO_STATE"] = str(root / "reader test")
        blocked = json.loads(invoke("run", "--account", "ci", "--json", "--", "echo", "check", code=125))
        assert blocked["state"] == "blocked" and blocked["exit"] is None, blocked
        env["STRATO_STATE"] = str(state)

    before = registry.read_bytes()
    for extra in ("--json", "--brief", "--ready", "ci"):
        assert invoke("accounts", "--ready", extra, code=125) == b""
        assert registry.read_bytes() == before

    # Preserve a hand-written registry byte for byte, including existing policy.
    launcher = root / "launcher"
    launcher.mkdir(mode=0o700)
    records = {"ci": dict(profile, disabled=True, identity="a" * 64),
               "agent": {"provider": "codex-agent", "env": "shared"},
               "vm": {"provider": "gemini", "workspace": "new", "launcher_dir": str(launcher)}}
    saved = json.dumps(dict(accounts=records, quota_command=str(root / "offline"),
                            quota_lock_dir=str(root))).encode() + b"\r\n"
    registry.write_bytes(saved)
    invoke(*add, *target, *binary)
    invoke("run", "--account", "ci", *preview, code=125)
    invoke(*add, "--provider", "codex", "-w", "profile-host", *binary, code=125)
    invoke(*add, "--provider", "ssh", "-w", "other", *binary, code=125)
    invoke(*add, *target, code=125)
    invoke(*add, *target, "--bin", cli, code=125)
    invoke(*add, *target, *binary, "--workspace", "profile-host", code=125)
    agent = ["accounts", "add", "agent", "--provider", "codex-agent", "--env"]
    invoke(*agent, "shared")
    invoke(*agent, "other", code=125)
    vm = ["accounts", "add", "vm", "--provider", "gemini", "-w", "new", "--launcher-dir"]
    invoke(*vm, launcher)
    invoke(*vm, root, code=125)
    assert registry.read_bytes() == saved and config.read_bytes() == original
    assert not list(state.rglob("meta.json"))
    env["STRATO_ACCOUNTS"] = str(accounts)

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

    for action in ("run", "submit"):
        for value in ("-1", "86401", "1.5", "abc"):
            invoke(action, "--account", "builder", "--wait-slot", value, *dry, code=125)
        for value in (0, 86400):
            plan = json.loads(invoke(action, "--account", "builder", "--wait-slot", str(value), *dry))
            assert plan.get("wait_slot", 0) == value and plan["state"] == "planned", plan
        invoke(action, "--profile", "ci", "--wait-slot", "1", *dry, code=125)

    manifest = root / "batch.json"
    row = ["--account", "builder", "--wait-slot", "30", "--", "probe"]
    manifest.write_text(json.dumps([row, row]), encoding="utf-8")
    plans = json.loads(invoke("batch", manifest, "--dry-run", "--json"))
    assert [plan["wait_slot"] for plan in plans] == [30, 30], plans
    manifest.write_text(json.dumps([row, [*row[:3], "86401", *row[4:]]]), encoding="utf-8")
    invoke("batch", manifest, "--dry-run", code=125)

    # Filesystem exceptions include paths. Cover direct and batch preflight,
    # then a failure after batch preflight but before claiming an account.
    options = ["--account", "builder", "--wait-slot", "1"]
    script = [*options, "--script", "private-canary.sh"]
    manifest.write_text(json.dumps([script]), encoding="utf-8")
    invoke("run", "--dry-run", *script, code=125)
    invoke("batch", manifest, "--dry-run", code=125)
    invoke("batch", manifest, "private-canary", code=125)

    bad = root / "private-canary"
    bad.touch()
    env["STRATO_STATE"] = str(bad)
    invoke("health", "--brief", code=125)
    invoke("status", "0" * 16, "--brief", code=125)
    manifest.write_text(json.dumps([[*options, "--", "private-canary"]]), encoding="utf-8")
    [failure] = json.loads(invoke("batch", manifest, code=125))
    assert failure["state"] == "unknown" and failure["exit"] is None, failure
    env["STRATO_STATE"] = str(state)

    if os.name != "nt":
        link = root / "private-canary.json"
        link.symlink_to(accounts)
        env["STRATO_ACCOUNTS"] = str(link)
        invoke("accounts", "--brief", code=125)
        invoke("run", *options, *dry, code=125)
        env["STRATO_ACCOUNTS"] = str(accounts)

    before = accounts.read_bytes()
    invoke("accounts", "enable", "builder")
    assert accounts.read_bytes() == before
    invoke("accounts", "disable", "builder")
    inventory(builder="disabled", spare="unavailable")
    assert invoke("accounts", "--ready") == b""
    invoke(*selected, *dry, code=125)
    invoke("accounts", "enable", "builder")
    inventory(builder="ready", spare="unavailable")
    assert invoke("accounts", "--ready") == b"builder\tssh\tready\tquota unchecked\n"
    plan = json.loads(invoke(*selected, *dry))
    assert (plan["account"], plan["provider"], plan["workspace"], plan["state"]) == (
        "builder", "ssh", "target-host", "planned"), plan

    invoke("accounts", "remove", "builder")
    inventory(spare="unavailable")
    invoke(*selected, *dry, code=125)
    invoke("accounts", "remove", "spare")
    inventory()
    assert not list(state.rglob("meta.json"))

    # SSH uses the caller's directory. Codex Cloud starts in an empty one.
    tools = root / "private-canary-tools"
    tools.mkdir()
    suffix = ".exe" if os.name == "nt" else ""
    ssh, codex = tools / ("ssh" + suffix), tools / ("codex" + suffix)
    if os.name == "nt":
        ssh.touch()
        codex.touch()
    else:
        ssh.symlink_to(sys.executable)
        codex.symlink_to(ssh)
    invoke("accounts", "add", "direct", "--provider", "ssh", "-w", "offline.invalid")
    invoke("accounts", "add", "agent", "--provider", "codex-agent")
    invoke("accounts", "add", "custom", "--provider", "codex-agent", "--bin", codex)
    env["PATH"] = tools.name
    rows = inventory(direct="ready", agent="unavailable", custom="ready")
    assert rows["agent"]["missing"] == ["codex"] and "missing" not in rows["custom"], rows
    assert b"agent\tcodex-agent\tunavailable\t" in invoke("accounts", "--brief")
    installed = {row["provider"]: row["installed"] for row in json.loads(invoke("doctor", "--json"))}
    assert installed["ssh"] and not installed["codex-agent"]
    blocked = json.loads(invoke("run", "--account", "agent", "--json", "--", "probe", code=125))
    assert blocked["state"] == "blocked" and "started_ms" not in blocked, blocked
    env["PATH"] += os.pathsep + str(tools)
    inventory(direct="ready", agent="ready", custom="ready")
    ssh.unlink()
    if os.name == "nt":
        codex.unlink()
    rows = inventory(direct="unavailable", agent="unavailable", custom="unavailable")
    assert rows["direct"]["missing"] == ["ssh"] and rows["custom"]["missing"] == ["--bin"], rows
