"""Disable a submitted POSIX job's account while its quota probe is in flight."""
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile


cli = Path(sys.argv[1]).resolve()
quota = r'''#!/usr/bin/env python3
from pathlib import Path
import socket
import sys

assert sys.argv[1:] == ["accounts"]
with socket.socket(socket.AF_UNIX) as gate:
    gate.settimeout(5)
    gate.connect(str(Path(__file__).parent / "gate"))
    if gate.recv(1) != b"x":
        sys.exit(1)
    print('{"edge":{"state":"ready","busy":false,"age_s":1,"remaining_pct":{"weekly":50}}}',
          flush=True)
    gate.sendall(b"y")
'''


# Keep the socket name short on macOS. Only the fake transport is on PATH.
with tempfile.TemporaryDirectory(dir="/tmp") as tmp, socket.socket(socket.AF_UNIX) as gate:
    root = Path(tmp)
    gate.bind(str(root / "gate"))
    gate.listen(1)
    gate.settimeout(8)
    (root / "python3").symlink_to(sys.executable)
    adapter = root / "quota"
    adapter.write_text(quota)
    adapter.chmod(0o700)
    ssh = root / "ssh"
    ssh.write_text('#!/bin/sh\nprintf x >> "$HOME/dispatched"\n')
    ssh.chmod(0o700)
    env = dict(HOME=tmp, PATH=tmp, STRATO_STATE=str(root / "state"),
               STRATO_ACCOUNTS=str(root / "accounts.json"), STRATO_CONFIG=str(root / "config.json"))

    def invoke(*args, code=0):
        result = subprocess.run([cli, *args], cwd=root, env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=10)
        assert result.returncode == code, result
        return result.stdout

    def submit(*, disable):
        job = json.loads(invoke("submit", "--account", "edge", "--json", "--", "probe"))
        try:
            # The worker has read the account but cannot have received a ready snapshot yet.
            with gate.accept()[0] as probe:
                probe.settimeout(5)
                if disable:
                    invoke("accounts", "disable", "edge")
                probe.sendall(b"x")
                assert probe.recv(1) == b"y", "quota probe failed before returning ready"
        finally:
            result = invoke("wait", job["id"], "--json", code=125 if disable else 0)
        done = json.loads(result)
        assert (done["id"], done["account"]) == (job["id"], "edge"), done
        expected = ("blocked", None) if disable else ("done", 0)
        assert (done["state"], done["exit"]) == expected, done

    invoke("accounts", "add", "edge", "--provider", "ssh", "-w", "my-host", "--bin", ssh)
    invoke("accounts", "quota", adapter)
    submit(disable=True)
    assert not (root / "dispatched").exists()

    # The identical quota reply permits dispatch when the account stays enabled.
    invoke("accounts", "enable", "edge")
    submit(disable=False)
    assert (root / "dispatched").read_bytes() == b"x"
