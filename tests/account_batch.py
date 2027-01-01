"""POSIX offline checks for account selection and preflight across batch rows."""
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
    manifest = root / "batch.json"
    calls = root / "calls"
    ssh = root / "fake transport"
    # Only the remote timeout command is on PATH. The accounts supply the transport.
    (root / "timeout").symlink_to(Path(timeout).absolute())
    env = dict(HOME=tmp, PATH=tmp, STRATO_STATE=str(state), STRATO_ACCOUNTS=str(root / "accounts.json"),
               STRATO_CONFIG=str(root / "config.json"))
    ssh.write_text(r"""#!/bin/sh
set -eu
printf 'start ' >> "$HOME/calls"
while [ "$#" -gt 0 ] && [ "$1" != -- ]; do shift; done
[ "$#" -eq 3 ] || exit 90
printf '%s\n' "$2" >> "$HOME/calls"
rc=0
/bin/sh -c "$3" || rc=$?
printf 'end %s %s\n' "$2" "$rc" >> "$HOME/calls"
exit "$rc"
""")
    ssh.chmod(0o700)

    def invoke(*args, code=0):
        result = subprocess.run([cli, *args], cwd=root, env=env, timeout=15,
                                stdin=subprocess.DEVNULL, capture_output=True)
        assert result.returncode == code, result
        return result

    for account, host in (("build", "build-host"), ("check", "check-host")):
        invoke("accounts", "add", account, "--provider", "ssh", "-w", host, "--bin", ssh)

    script = root / "check result.sh"
    script.write_text(r"""printf '<%s>' "$1"; printf 'checked\n' >&2""")
    check = ["--account", "check", "--script", script.name, "--timeout", "7", "--", "two $words"]
    batch = ["batch", manifest, "--jobs", "1", "--json"]

    # Even the valid first row must stay unstarted if a later account is missing.
    manifest.write_text(json.dumps([check, ["--account", "missing", "--", "/bin/true"]]))
    failure = invoke(*batch, code=125)
    assert b"batch entry 2" in failure.stderr, failure
    assert not calls.exists() and not list(state.rglob("meta.json"))

    slow = ["--account", "build", "--timeout", "1", "--", "/bin/sleep", "5"]
    manifest.write_text(json.dumps([slow, check]))
    jobs = json.loads(invoke(*batch, code=124).stdout)
    assert calls.read_text().splitlines() == [
        "start build-host", "end build-host 124", "start check-host", "end check-host 0"]
    assert [(j["account"], j["provider"], j["timeout"], j["script"], j["state"], j["exit"])
            for j in jobs] == [("build", "ssh", 1, False, "failed", 124),
                               ("check", "ssh", 7, True, "done", 0)], jobs
    for job in jobs:
        result = invoke("result", job["id"], "--json", code=job["exit"])
        assert json.loads(result.stdout)["account"] == job["account"], result
    logs = invoke("logs", jobs[1]["id"])
    assert (logs.stdout, logs.stderr) == (b"<two $words>", b"checked\n"), logs

    # The first mock disables the second account after both rows pass preflight.
    calls.write_text("")
    disable = ["--account", "build", "--", str(cli), "accounts", "disable", "check"]
    manifest.write_text(json.dumps([disable, check]))
    jobs = json.loads(invoke(*batch, code=125).stdout)
    assert [(j["state"], j["exit"]) for j in jobs] == [("done", 0), ("blocked", None)], jobs
    assert calls.read_text().splitlines() == ["start build-host", "end build-host 0"]

    # A blocked row without a job ID still occupies its original line.
    invoke("accounts", "enable", "check")
    calls.write_text("")
    compact = invoke(*batch[:-1], "--brief", code=125)
    first, second = compact.stdout.splitlines()
    assert not compact.stderr and first[16:] == b"\tdone\t0" and second == b"-\tblocked\t-"
    assert invoke("status", first[:16].decode(), "--brief").stdout == b"done\t0\n"
    assert calls.read_text().splitlines() == ["start build-host", "end build-host 0"]
