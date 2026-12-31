"""Exercise bounded SSH receipts offline with the real remote Python wrapper."""
from base64 import b64encode
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


cli = Path(sys.argv[1]).resolve()
gnu_timeout = shutil.which("timeout")
if not gnu_timeout:
    sys.exit("GNU timeout is required on PATH")

fake = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
from pathlib import Path

assert sys.argv[-2] == "build"
command = ["/bin/sh", "-c", sys.argv[-1]]
mode = os.environ["MODE"]
with open("calls", "a") as calls:
    print("ssh", file=calls)
if mode == "raw":
    os.execv(command[0], command)

# Inherit SSH stdin so the command runs the actual source sent by the CLI.
assert sys.argv[-1] in ("exec python3 -I -", "python3 -I -")
reply = subprocess.check_output(command, timeout=8)
Path("wire").write_bytes(reply)
if mode == "corrupt":
    receipt = json.loads(reply)
    receipt["stderr_sha256"] = "0" * 64
    reply = json.dumps(receipt).encode()
sys.stdout.buffer.write(reply)
if mode == "disconnect":
    sys.exit(255)
'''

# Cross a 64 KiB read boundary. The streams have different lengths and binary tails.
program = r'''
import sys
sys.stdout.buffer.write(bytes(range(256)) * 259 + b'\xff\0')
sys.stderr.buffer.write(b'err\0\x80!\r\n')
sys.exit(int(sys.argv[1]))
'''
streams = (bytes(range(256)) * 259 + b"\xff\0", b"err\0\x80!\r\n")


def check(provider, limit, code=0, mode="capture"):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        env = dict(HOME=tmp, PATH=tmp, STRATO_STATE=str(root / "state"), MODE=mode)
        (root / "python3").symlink_to(sys.executable)
        (root / "ssh").write_text(fake)
        (root / "ssh").chmod(0o700)
        if mode == "raw":
            (root / "timeout").symlink_to(Path(gnu_timeout).absolute())

        def invoke(*args):
            return subprocess.run([cli, *args], cwd=root, env=env, capture_output=True, timeout=12)

        option = "--tail" if mode == "raw" else "--capture"
        run = invoke("run", "--provider", provider, "-w", "build", option, str(limit),
                     "--json", "--", "python3", "-I", "-c", program, str(code))
        assert run.stdout, run
        assert (root / "calls").read_text().splitlines() == ["ssh"], run
        job = json.loads(run.stdout)
        query = invoke("status", job["id"], "--json")
        assert query.returncode == 0, query
        status = json.loads(query.stdout)
        assert (job["state"], job["exit"]) == (status["state"], status["exit"]), status
        logs = invoke("logs", job["id"])
        assert logs.returncode == 0, logs
        if mode == "raw":
            assert run.returncode == code and (logs.stdout, logs.stderr) == streams, job
            return

        wire = json.loads((root / "wire").read_bytes())
        assert (wire["job"], wire["exit"]) == (job["id"], code), wire
        if mode in ("corrupt", "disconnect"):
            assert run.returncode == 125 and status["state"] == "unknown" and status["exit"] is None, status
            assert not logs.stdout and not logs.stderr, logs
            return

        assert run.returncode == code and status["exit"] == code, status
        assert status["state"] == ("failed" if code else "done"), status
        for key, full in zip(("stdout", "stderr"), streams):
            tail = full[-limit:] if limit else b""
            assert wire[key] == b64encode(tail).decode("ascii"), key
            assert getattr(logs, key) == tail, key
            dropped = key + "_dropped"
            assert wire[dropped] == status[dropped] == len(full) - len(tail), status


with tempfile.TemporaryDirectory() as tmp:
    env = dict(HOME=tmp, PATH=tmp, STRATO_STATE=str(Path(tmp) / "state"))
    for provider in ("local", "claude", "codex-agent", "colab", "colab-ssh", "dock", "raft", "gemini"):
        args = [cli, "run", "--dry-run", "--provider", provider]
        if provider in ("colab-ssh", "dock", "raft", "gemini"):
            args += ["-w", "build"]
        for option, expected in (("--tail", 0), ("--capture", 125)):
            result = subprocess.run([*args, option, "1", "--", "true"], env=env, cwd=tmp,
                                    capture_output=True, timeout=5)
            assert result.returncode == expected, result

check("ssh", 5, code=255)
check("codex", 0)
check("codex", 4097)
check("ssh", 5, mode="corrupt")
check("codex", 5, mode="disconnect")
check("ssh", 0, mode="raw")
