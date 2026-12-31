"""Offline Colab CLI tests. Only the generated test packet runs locally."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile


cli = Path(sys.argv[1]).resolve()
fake = r'''#!/usr/bin/env python3
import json, os, subprocess, sys, time
from pathlib import Path

assert sys.argv[1:4] == ["run", "--timeout", "0"]
[packet] = map(Path, sys.argv[4:])
assert packet.is_absolute() and packet.name == "job.py"
state = Path(os.environ["STRATO_STATE"])
assert state.is_absolute() and state.resolve(strict=True) in packet.resolve(strict=True).parents
assert packet.parent.stat().st_mode & 0o077 == 0
assert packet.stat().st_mode & 0o077 == 0

mode = os.environ["CASE"]
print(f"[colab] Session READY (run-abcdef). Executing {packet}...", file=sys.stderr)
output = subprocess.check_output([sys.executable, "-I", packet], timeout=8)
if mode == "corrupt":
    receipt = json.loads(output)
    receipt["stderr_sha256"] = "0" * 64
    output = (json.dumps(receipt, separators=(",", ":")) + "\n").encode()
with (Path.home() / "calls").open("a") as calls:
    print(packet, file=calls)
if mode == "interrupt":
    # Interrupt the transport while its receipt is still unavailable.
    (packet.parent.parent / "cancel").touch()
    time.sleep(4)
# Colab forwards stream bytes without wrapping. A connection can fail
# before or after the receipt arrives, independently of the command exit.
if mode != "lost":
    sys.stdout.buffer.write(output)
    sys.stdout.buffer.flush()
if mode in ("lost", "late_failure"):
    print("Connection closed", file=sys.stderr)
    sys.exit(1)
print("[colab] Stopping session 'run-abcdef'...", file=sys.stderr)
if mode == "teardown":
    print("[colab] Failed to stop session 'run-abcdef' (offline).", file=sys.stderr)
else:
    print("[colab] Session terminated.", file=sys.stderr)
'''


def check(mode, state, code=None):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        store = root / "state"
        if mode == "success":
            # Exercise a symlinked parent like macOS /var on every platform.
            (root / "physical").mkdir()
            (root / "alias").symlink_to(root / "physical", target_is_directory=True)
            store = root / "alias" / "state"
        (root / "python3").symlink_to(sys.executable)
        colab = root / "colab"
        colab.write_text(fake)
        colab.chmod(0o700)
        env = dict(PATH=tmp, HOME=tmp, STRATO_STATE=str(store), CASE=mode)
        program = r"""
import sys, time
assert sys.argv[1] == "a '$HOME' b"
if sys.argv[2] == "python":
    assert sys.stdin.buffer.read() == b""
if sys.argv[2] == "timeout":
    time.sleep(5)
else:
    sys.stdout.buffer.write(b"abcOUT\0")
    sys.stderr.buffer.write(b"12345\xffERR")
    sys.exit(7 if sys.argv[2] == "exit" else 0)
"""
        timeout = "1" if mode == "timeout" else "5"
        command = ["--", sys.executable, "-c", program]
        source = None
        if mode == "python":
            command = ["--python", "-", "--"]
            source = b"# private-colab-source\n" + program.encode()
        result = subprocess.run(
            [cli, "run", "--provider", "colab", "--timeout", timeout, "--tail", "4",
             *command, "a '$HOME' b", mode],
            cwd=root, env=env, input=source, capture_output=True, timeout=15)
        assert (root / "calls").exists(), (mode, result)
        [packet] = (root / "calls").read_text().splitlines()
        scratch = Path(packet).parent
        assert not scratch.exists(), (mode, scratch)
        job_dir = scratch.parent
        listing = subprocess.run([cli, "list", "--json"], cwd=root, env=env,
                                 capture_output=True, check=True, timeout=5)
        [job] = json.loads(listing.stdout)
        assert job["state"] == state, (mode, job, result)
        assert job.get("exit") == code, (mode, job)
        if mode == "python":
            assert job["script"] is True and job["python_script"] is True and job["argc"] == 2
            assert b"private-colab-source" not in result.stdout + result.stderr + listing.stdout
            assert all(b"private-colab-source" not in p.read_bytes() for p in store.rglob("*") if p.is_file())
        metadata = job_dir / "receipt.json"
        out, err = job_dir / "stdout", job_dir / "stderr"
        if state == "unknown":
            assert result.returncode != 0, result
            assert not metadata.exists()
            assert not any(p.read_bytes() for p in (out, err) if p.exists())
            return
        assert result.returncode == code, (mode, result)
        timed_out = mode == "timeout"
        assert out.read_bytes() == (b"" if timed_out else b"OUT\0")
        assert err.read_bytes() == (b"" if timed_out else b"\xffERR")
        assert json.loads(metadata.read_text()) == {
            "stdout_dropped": 0 if timed_out else 3,
            "stderr_dropped": 0 if timed_out else 5,
        }


check("corrupt", "unknown")
check("interrupt", "unknown")
check("lost", "unknown")
check("exit", "failed", 7)
check("timeout", "failed", 124)
check("success", "done", 0)
check("python", "done", 0)
check("teardown", "done", 0)
check("late_failure", "done", 0)
