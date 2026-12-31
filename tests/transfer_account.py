"""Offline POSIX checks for account-scoped transfers and dispatch locks."""
import fcntl
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile


cli = Path(sys.argv[1]).resolve(strict=True)
with tempfile.TemporaryDirectory(prefix="stratopass transfer ") as tmp:
    root = Path(tmp).resolve()
    env = dict(HOME=str(root), PATH=str(root), TEST_CLI=str(cli), STRATO_STATE=str(root / "state"),
               STRATO_ACCOUNTS=str(root / "accounts.json"), STRATO_CONFIG=str(root / "config.json"))
    trace = root / "calls"
    client = root / "configured ssh"
    adapter = root / "quota"
    (root / "src").write_bytes(b"payload")
    # Record attempts even if a transport failure would give the same exit code.
    for tool, mark in ((client, "C"), (root / "ssh", "S")):
        tool.write_text(f'#!/bin/sh\nprintf {mark} >> "$HOME/calls"\nexit 99\n')
        tool.chmod(0o700)
    adapter.write_text(r'''#!/bin/sh
set -eu
printf Q >> "$HOME/calls"
IFS= read -r reply < "$HOME/reply"
if [ -n "${DISABLE_DURING_QUOTA:-}" ]; then
    "$TEST_CLI" accounts disable "$DISABLE_DURING_QUOTA" >/dev/null
    printf D >> "$HOME/calls"
fi
printf '%s\n' "$reply"
''')
    adapter.chmod(0o700)

    def invoke(*args, code=0, calls="", error=None):
        trace.write_text("")
        result = subprocess.run([cli, *args], cwd=root, env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=10)
        assert result.returncode == code, result
        assert trace.read_text() == calls, (args, trace.read_text(), calls)
        if error is not None:
            assert error in result.stderr, result
        return result.stdout

    def reject(name, calls=""):
        for action in ("push", "pull"):
            out = invoke(action, "--account", name, "src", "dest", code=125, calls=calls)
            assert not out and not (root / "dest").exists(), (action, name)

    reject("missing")
    for provider, target in (("colab-ssh", ["-w", "host"]), ("codex-agent", [])):
        invoke("accounts", "add", "other", "--provider", provider, "--bin", client, *target)
        reject("other")
        invoke("accounts", "remove", "other")

    invoke("accounts", "add", "edge", "--provider", "ssh", "-w", "host", "--bin", client)
    invoke("accounts", "disable", "edge")
    reject("edge")
    invoke("accounts", "enable", "edge")
    client.chmod(0o600)
    reject("edge")  # An unusable configured binary must not fall back to PATH.
    client.chmod(0o700)

    invoke("accounts", "add", "cloud", "--provider", "codex", "-w", "cloud-host", "--bin", client)
    locks = root / "shared"
    locks.mkdir(mode=0o700)
    ready = dict(state="ready", busy=False, age_s=1, remaining_pct={"weekly": 50}, identity="a" * 64)

    def quota(row):
        (root / "reply").write_text(json.dumps(dict(edge=row, cloud=row)) + "\n")

    quota(ready)
    invoke("accounts", "quota", adapter, "--pin", "--lock-dir", locks, calls="Q")
    accounts = json.loads(invoke("accounts", "--json", calls="Q"))
    for name in ("edge", "cloud"):
        assert accounts[name]["state"] == "ready", accounts
        for directory in (root / ".slots", locks):
            with (directory / f"{name}.lock").open("r+b") as slot:
                fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
                reject(name)

    # Transfers have no job directory. A caller's cancel file must not stop quota or SSH.
    (root / "cancel").touch()
    reject("cloud", calls="QC")  # The mock transport deliberately exits 99.
    (root / "cancel").unlink()

    # Hold edge's pin throughout SSH. A nested pull via cloud must stop before a second probe.
    client.write_text(r'''#!/bin/sh
printf C >> "$HOME/calls"
if [ -z "$NESTED" ]; then
    NESTED=1 "$TEST_CLI" pull --account cloud src dest
    [ "$?" -eq 125 ] && printf B >> "$HOME/calls"
fi
exit 99
''')
    invoke("push", "--account", "edge", "src", "dest", code=125, calls="QCB")

    # A successful pull must hold the same pin against a push via the other alias.
    remote = root / "remote"
    remote.mkdir()
    data = bytes(range(256)) * 1024 + b"\x00\xff\n"
    (remote / "src").write_bytes(data)
    env["PYTHON_DIR"] = str(Path(sys.executable).parent)
    client.write_text(r'''#!/bin/sh
printf C >> "$HOME/calls"
while [ "$#" -gt 0 ] && [ "$1" != "--" ]; do shift; done
[ "$#" -eq 3 ] && [ -z "$NESTED" ] || exit 98
case "$2" in
    host) printf E >> "$HOME/calls" ;;
    cloud-host)
        NESTED=1 "$TEST_CLI" push --account edge src nested </dev/null
        [ "$?" -eq 125 ] || exit 97
        printf B >> "$HOME/calls" ;;
    *) exit 98 ;;
esac
cd "$HOME/remote" || exit 96
# Corrupt only the payload and leave the helper's digest trailer intact.
if [ -n "$CORRUPT_PULL" ]; then printf x; fi
PATH="$PYTHON_DIR:/usr/bin:/bin" exec /bin/sh -c "$3"
''')
    pull = ("pull", "--account", "cloud", "src", "download")
    env["CORRUPT_PULL"] = "1"
    out = invoke(*pull, code=125, calls="QCB", error=b"checksum mismatch")
    del env["CORRUPT_PULL"]
    assert not out and not (root / "download").exists() and not list(root.glob(".sf-*"))

    # Retrying the same destination requires both the alias and identity locks again.
    out = invoke(*pull, calls="QCB")
    assert out == hashlib.sha256(data).hexdigest().encode() + b"\n", out
    assert (root / "download").read_bytes() == data

    # For empty files both commands still print only the digest.
    (root / "empty").touch()
    digest = hashlib.sha256(b"").hexdigest().encode() + b"\n"
    out = invoke("push", "--account", "edge", "empty", "empty", calls="QCE")
    assert out == digest, out
    assert (remote / "empty").read_bytes() == b""
    out = invoke("pull", "--account", "cloud", "empty", "copy", calls="QCB")
    assert out == digest, out
    assert (root / "copy").read_bytes() == b""
    assert not any((root / "state" / "jobs").glob("*"))

    # Reject an existing destination before invoking either quota or SSH.
    (remote / "src").write_bytes(b"replacement")
    out = invoke(*pull, code=125)
    assert not out and (root / "download").read_bytes() == data

    for row in (dict(ready, age_s=901), dict(ready, identity="b" * 64)):
        quota(row)
        for name in ("edge", "cloud"):
            reject(name, calls="Q")

    # A ready reply cannot authorize dispatch if the account changed during the probe.
    quota(ready)
    for action, name in (("push", "edge"), ("pull", "cloud")):
        env["DISABLE_DURING_QUOTA"] = name
        out = invoke(action, "--account", name, "src", "dest", code=125, calls="QD")
        assert not out and not (root / "dest").exists(), (action, name)
