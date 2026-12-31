"""Offline CLI checks for replaying output after a signal or a program timeout."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile


cli = Path(sys.argv[1]).resolve()
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    env = dict(PATH=tmp, HOME=tmp, STRATO_STATE=str(root / "state"))
    (root / "python3").symlink_to(sys.executable)
    colab = root / "colab"
    colab.write_text('#!/bin/sh\nexec python3 -I "$4"\n')
    colab.chmod(0o700)

    def invoke(*args):
        return subprocess.run([cli, *args], cwd=root, env=env, capture_output=True, timeout=10)

    # A signalled local program fails with 128 + signal. A remote program
    # timeout must still leave time for the transport to deliver its receipt.
    for provider, stop, code, prefix in (
        ("local", "os.kill(os.getpid(), signal.SIGKILL)", 137, b"pre-"),
        ("colab", "time.sleep(5)", 124, b""),
    ):
        program = ("import os, signal, time; "
                   "os.write(1, b'pre-out'); os.write(2, b'pre-err'); " + stop)
        run = invoke("run", "--json", "--provider", provider, "--timeout", "1",
                     "--tail", "3", "--", "python3", "-I", "-c", program)
        assert run.returncode == code, run
        job = json.loads(run.stdout)
        assert (job["state"], job["exit"]) == ("failed", code), job
        if provider == "colab":
            assert (job["stdout_dropped"], job["stderr_dropped"]) == (4, 4), job

        replay = invoke("result", job["id"])
        assert replay.returncode == code, replay
        assert (replay.stdout, replay.stderr) == (prefix + b"out", prefix + b"err"), replay
