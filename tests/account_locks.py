"""Offline POSIX checks for account and caller locks across worker detachment."""
import fcntl
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile


cli = Path(sys.argv[1]).resolve()
fake = r"""#!/usr/bin/env python3
from pathlib import Path
import socket
import sys

root = Path(__file__).parent
with (root / "calls").open("ab") as calls:
    first = calls.tell() == 0
    calls.write(b"x")
if sys.argv[-3:-1] != ["--", "my-host"]:
    sys.exit(90)
if first:
    with socket.socket(socket.AF_UNIX) as gate:
        gate.settimeout(40)
        gate.connect(str(root / "gate"))
        if gate.recv(1) != b"x":
            sys.exit(91)
print("finished")
"""

# Keep the Unix socket name within the macOS limit even with a long TMPDIR.
with tempfile.TemporaryDirectory(dir="/tmp") as tmp, socket.socket(socket.AF_UNIX) as gate:
    root = Path(tmp)
    gate.bind(str(root / "gate"))
    gate.listen(1)
    gate.settimeout(5)
    ssh = root / "fake-ssh"
    ssh.write_text(fake)
    ssh.chmod(0o700)
    (root / "python3").symlink_to(sys.executable)
    env = dict(HOME=tmp, PATH=tmp, STRATO_STATE=str(root / "state"),
               STRATO_ACCOUNTS=str(root / "accounts.json"), STRATO_CONFIG=str(root / "config.json"))

    def invoke(*args, code=0, pass_fds=()):
        result = subprocess.run([cli, *args], cwd=root, env=env, timeout=5,
                                stdin=subprocess.DEVNULL, capture_output=True, pass_fds=pass_fds)
        assert result.returncode == code, result
        return result.stdout

    def check_state(expected, **aliases):
        inventory = json.loads(invoke("accounts", "--json"))
        aliases["edge"] = (expected, expected == "busy")
        for name, (state, busy) in aliases.items():
            account = inventory[name]
            assert account["state"] == state and account["busy"] is busy, account

    def set_quota(entries):
        adapter.write_text("#!/bin/sh\necho '" + json.dumps(entries) + "'\n")

    def set_locks(directory):
        directory.mkdir(mode=0o700)
        invoke("accounts", "quota", adapter, "--lock-dir", directory)
        config = json.loads(Path(env["STRATO_ACCOUNTS"]).read_text())
        assert directory.samefile(config["quota_lock_dir"])

    def check_worker(new_locks=None, *, pinned=False):
        calls = root / "calls"
        calls.write_bytes(b"")
        command = ["--account", "edge", "--", "probe"]
        caller_lock = root / "caller.lock"
        with caller_lock.open("wb") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            job = json.loads(invoke("submit", "--json", *command, pass_fds=(held.fileno(),)))
        # The submitter has exited and the transport has started. Only the worker
        # can still hold the account lock. Release it even if an assertion fails.
        worker, _ = gate.accept()
        with worker:
            try:
                check_state("busy")
                # A leaked copy would keep the caller's flock alive after close.
                with caller_lock.open("r+b") as probe:
                    fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if new_locks is not None:
                    set_locks(new_locks)
                    check_state("busy")
                blocked = json.loads(invoke("run", "--json", *command, code=125))
                assert blocked["state"] == "blocked" and blocked["exit"] is None, blocked
                if pinned:
                    # Two names can share a subscription even in separate registries.
                    original = env["STRATO_ACCOUNTS"]
                    for registry in (original, str(other)):
                        env["STRATO_ACCOUNTS"] = registry
                        check_state("busy", alias=("busy", True), separate=("ready", False))
                        blocked = json.loads(invoke("run", "--json", "--account", "alias",
                                                    "--", "probe", code=125))
                        assert blocked["state"] == "blocked" and blocked["exit"] is None, blocked
                    env["STRATO_ACCOUNTS"] = original
                    # Missing quota must not inherit the busy peer's data or hide its lock.
                    set_quota(dict(edge=rows["edge"], separate=dict(rows["separate"], age_s=901)))
                    check_state("busy", alias=("unavailable", True), separate=("stale", False))
                    set_quota(rows)
                assert calls.read_bytes() == b"x"
                check_state("busy")
            finally:
                worker.sendall(b"x")
                output = invoke("wait", job["id"])
        assert output == b"finished\n", output
        check_state("ready")
        if pinned:
            command[1] = "alias"
        output = invoke("run", *command)
        assert output == b"finished\n", output
        assert calls.read_bytes() == b"xx"

    invoke("accounts", "add", "edge", "--provider", "ssh", "--bin", ssh, "-w", "my-host")
    check_worker()

    # Moving the shared lock must leave the alias busy even with spare capacity.
    adapter = root / "quota"
    ready = dict(state="ready", age_s=1, busy=False, remaining_pct={"weekly": 50})
    set_quota(dict(edge=ready))
    adapter.chmod(0o700)
    set_locks(root / "old locks")
    check_worker(root / "new locks")

    # Pin the same identity under two aliases and a distinct one under a third.
    rows = {}
    for name, digit in (("edge", "a"), ("alias", "A"), ("separate", "b")):
        if name != "edge":
            invoke("accounts", "add", name, "--provider", "ssh", "--bin", ssh, "-w", "my-host")
        rows[name] = dict(ready, identity=digit * 64)
    set_quota(rows)
    invoke("accounts", "quota", adapter, "--pin")
    other = root / "other" / "accounts.json"
    other.parent.mkdir(mode=0o700)
    other.write_bytes(Path(env["STRATO_ACCOUNTS"]).read_bytes())
    other.chmod(0o600)
    check_worker(pinned=True)
    for directory in (root / ".slots", root / "new locks"):
        assert not any("a" * 64 in item.name for item in directory.iterdir())
