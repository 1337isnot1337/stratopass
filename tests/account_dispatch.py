"""Offline POSIX dispatch through a named SSH account."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


cli = Path(sys.argv[1]).resolve()
timeout = shutil.which("timeout")
if not timeout:
    sys.exit("GNU timeout is required on PATH")

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    state = root / "state"
    calls = root / "calls"
    ssh = root / "private transport"
    # The remote wrapper needs timeout. No real ssh is reachable through PATH.
    (root / "timeout").symlink_to(Path(timeout).absolute())
    env = dict(HOME=tmp, PATH=tmp, STRATO_STATE=str(state), STRATO_ACCOUNTS=str(root / "accounts.json"),
               STRATO_CONFIG=str(root / "private-config.json"), TEST_TOKEN="env-canary-315")
    ssh.write_text(r"""#!/bin/sh
set -eu
printf x >> "$HOME/calls"
while [ "$#" -gt 0 ] && [ "$1" != -- ]; do shift; done
[ "$#" -eq 3 ] && [ "$2" = my-host ] || exit 90
exec /bin/sh -c "$3"
""")
    ssh.chmod(0o700)

    def invoke(*args, code=0):
        result = subprocess.run([cli, *args], cwd=root, env=env, timeout=15,
                                stdin=subprocess.DEVNULL, capture_output=True)
        assert result.returncode == code, result
        return result.stdout, result.stderr

    invoke("accounts", "add", "edge", "--provider", "ssh", "--bin", ssh, "-w", "my-host")
    marker = "argv-canary-7319 with 'quotes'"
    command = ["--", "/bin/sh", "-c", r"""printf '%s\n' "$1"
printf 'diagnostic\n' >&2
exit 23""", "probe", marker]
    streams = ((marker + "\n").encode(), b"diagnostic\n")
    output = invoke("run", "--account", "edge", *command, code=23)
    assert output == streams, output
    [first] = json.loads(invoke("list", "--json")[0])
    second = json.loads(invoke("submit", "--account", "edge", "--json", *command)[0])
    assert first["id"] != second["id"]
    output = invoke("wait", second["id"], code=23)
    assert output == streams, output
    assert calls.read_bytes() == b"xx"

    for job in (first, second):
        status = json.loads(invoke("status", job["id"], "--json")[0])
        assert (status["account"], status["provider"], status["state"], status["exit"]) == (
            "edge", "ssh", "failed", 23), status
        raw = (state / "jobs" / job["id"] / "meta.json").read_text()
        record = json.loads(raw)
        assert record["account"] == "edge"
        assert not {"profile", "argv", "bin", "env"}.intersection(record)
        for private in ("argv-canary-7319", env["TEST_TOKEN"], env["STRATO_CONFIG"],
                        env["STRATO_ACCOUNTS"], ssh.name):
            assert private not in raw

    # An unknown account must not silently select a profile of the same name.
    config = Path(env["STRATO_CONFIG"])
    profile = dict(provider="ssh", workspace="my-host", bin=str(ssh))
    config.write_text(json.dumps({"profiles": {"missing": profile}}))
    config.chmod(0o600)
    invoke("run", "--account", "missing", *command, code=125)
    invoke("accounts", "disable", "edge")
    invoke("run", "--account", "edge", *command, code=125)
    assert calls.read_bytes() == b"xx"
