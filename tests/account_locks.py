"""Offline POSIX check that a detached worker keeps its named account busy."""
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
        gate.settimeout(15)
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

    def invoke(*args, code=0):
        result = subprocess.run([cli, *args], cwd=root, env=env, timeout=5,
                                stdin=subprocess.DEVNULL, capture_output=True)
        assert result.returncode == code, result
        return result.stdout

    def account_state():
        return json.loads(invoke("accounts", "--json"))["edge"]["state"]

    invoke("accounts", "add", "edge", "--provider", "ssh", "--bin", ssh, "-w", "my-host")
    command = ["--account", "edge", "--", "probe"]
    job = json.loads(invoke("submit", "--json", *command))
    # The submitter has exited and the transport has started. Only the worker
    # can still hold the account lock. Release it even if an assertion fails.
    worker, _ = gate.accept()
    with worker:
        try:
            assert account_state() == "busy"
            invoke("run", *command, code=125)
            assert (root / "calls").read_bytes() == b"x"
            assert account_state() == "busy"
        finally:
            worker.sendall(b"x")
            output = invoke("wait", job["id"])
    assert output == b"finished\n", output
    assert account_state() == "ready"
    output = invoke("run", *command)
    assert output == b"finished\n", output
    assert (root / "calls").read_bytes() == b"xx"
