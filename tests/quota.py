"""Offline POSIX checks for quota decisions before account dispatch."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile


cli = Path(sys.argv[1]).resolve(strict=True)
identity = "ab12cd34" * 8
ready = dict(state="ready", busy=False, age_s=1, remaining_pct={"weekly": 50}, identity=identity)

with tempfile.TemporaryDirectory(prefix="stratopass quota ") as tmp:
    root = Path(tmp).resolve()
    state = root / "state"
    trace = root / "calls"
    reply = root / "reply"
    adapter = root / "quota adapter"
    ssh = root / "fake ssh"
    env = dict(HOME=str(root), PATH=str(root), STRATO_STATE=str(state),
               STRATO_ACCOUNTS=str(root / "accounts.json"), STRATO_CONFIG=str(root / "config.json"))

    # Record every attempt, including calls with the wrong arguments or a nonzero exit.
    adapter.write_text(r'''#!/bin/sh
set -eu
root=${0%/*}
printf Q >> "$root/calls"
[ "$#" -eq 1 ] && [ "$1" = accounts ] || exit 91
{
    IFS= read -r code
    IFS= read -r data
} < "$root/reply"
printf '%s\n' "$data"
if [ "$code" != 0 ]; then printf '%s\n' "$data" >&2; fi
exit "$code"
''')
    ssh.write_text(r'''#!/bin/sh
printf S >> "${0%/*}/calls"
printf dispatched
''')
    for tool in (adapter, ssh):
        tool.chmod(0o700)

    def invoke(*args, code=0, calls=""):
        trace.write_text("")
        result = subprocess.run([cli, *args], cwd=root, env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=15)
        assert identity.encode() not in result.stdout + result.stderr, args
        assert result.returncode == code, result
        assert trace.read_text() == calls, (args, trace.read_text(), calls)
        return result.stdout

    invoke("accounts", "quota", adapter, code=125)
    invoke("accounts", "add", "edge", "--provider", "ssh", "-w", "my-host", "--bin", ssh)
    invoke("accounts", "quota", adapter.name, code=125)
    invoke("accounts", "quota", adapter)
    run = ["run", "--account", "edge", "--json"]
    command = ["--", "echo", "offline"]
    plan = json.loads(invoke(*run, "--dry-run", *command))
    assert plan["state"] == "planned" and not list(state.rglob("meta.json")), plan

    def check(rows, *, error=0, allowed=False):
        reply.write_text(f"{error}\n{json.dumps(rows)}\n")
        account = json.loads(invoke("accounts", "--json", calls="Q"))["edge"]
        assert (account["state"] == "ready") == allowed, account
        job = json.loads(invoke(*run, *command, code=0 if allowed else 125,
                                calls="QS" if allowed else "Q"))
        expected = ("done", 0) if allowed else ("blocked", None)
        assert (job["state"], job["exit"]) == expected and job["account"] == "edge", job
        if allowed:
            assert invoke("logs", job["id"]) == b"dispatched"

    check({"edge": dict(ready, age_s=86400)})
    check({"edge": dict(ready, busy=True)})
    check({"other": ready})
    check({"edge": dict(ready, remaining_pct={"weekly": 0})})
    # A ready-looking response is invalid when the adapter itself failed.
    check({"edge": ready}, error=17)
    check({"edge": {k: v for k, v in ready.items() if k != "identity"}}, allowed=True)
    check({"edge": ready}, allowed=True)
    invoke("accounts", "--brief", calls="Q")
    invoke("list", "--json")
    for meta in state.rglob("meta.json"):
        assert identity.encode() not in meta.read_bytes()

    invoke("accounts", "quota", "off")
    assert json.loads(invoke("accounts", "--json"))["edge"]["state"] == "ready"
    assert json.loads(invoke(*run, *command, calls="S"))["state"] == "done"
