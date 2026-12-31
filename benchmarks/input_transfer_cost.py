"""Compare SSH --capture stdin on Linux with two trusted builds, offline.

Run input_transfer_cost.py BASELINE CANDIDATE. Discard one warmup per build
and alternate their order for three trials. Wall and child CPU times cover
the CLI, a local SSH shim that buffers the request, and the real wrapper and
workload. Wire counts include the remote command, stdin and both reply streams
before SSH framing, encryption or compression. No network latency is simulated.
"""
from hashlib import sha256, shake_256
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
import time


SIZE = 1024 * 1024
SAMPLES = 3
PROGRAM = r"""import hashlib, sys
data = sys.stdin.buffer.read()
sys.stdout.buffer.write(b'out\0' + hashlib.sha256(data).digest())
sys.stderr.buffer.write(b'err\xff' + len(data).to_bytes(8, 'little'))
raise SystemExit(23)
"""
SSH = r"""
import os, subprocess, sys
if sys.argv[-3:-1] != ["--", "synthetic"]:
    sys.exit(1)
# A second dispatch must fail before starting the workload.
with open("wire", "x") as counts:
    cmd = sys.argv[-1]
    request = sys.stdin.buffer.read()
    r = subprocess.run(["/bin/sh", "-c", cmd], input=request, capture_output=True, timeout=15)
    print(len(os.fsencode(cmd)), len(request), len(r.stdout), len(r.stderr), file=counts)
sys.stdout.buffer.write(r.stdout)
sys.stderr.buffer.write(r.stderr)
sys.exit(r.returncode)
"""


def child_cpu_ms():
    import resource
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return (usage.ru_utime + usage.ru_stime) * 1000


def sample(binary, data):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        # Only these two executables are available by name, even if SSH fails.
        (root / "python3").symlink_to(sys.executable)
        ssh = root / "ssh"
        ssh.write_text(f"#!{sys.executable} -IS\n" + SSH)
        ssh.chmod(0o700)
        env = dict(HOME=tmp, TMPDIR=tmp, PATH=tmp, STRATO_STATE=str(root / "state"))
        args = [binary, "run", "--provider", "ssh", "-w", "synthetic", "--timeout", "10",
                "--capture", "64", "--stdin", "-", "--", "python3", "-I", "-c", PROGRAM]
        before = child_cpu_ms()
        start = time.perf_counter()
        result = subprocess.run(args, cwd=tmp, env=env, input=data, capture_output=True, timeout=55)
        wall = (time.perf_counter() - start) * 1000
        cpu = child_cpu_ms() - before

        expected = (23, b"out\0" + sha256(data).digest(), b"err\xff" + SIZE.to_bytes(8, "little"))
        if (result.returncode, result.stdout, result.stderr) != expected:
            raise ValueError("incorrect program result")
        job, = (root / "state" / "jobs").iterdir()
        meta = json.loads((job / "meta.json").read_bytes())
        if (meta["capture"] is not True or meta["state"] != "failed" or meta["exit"] != 23
                or meta["stdout_dropped"] != 0 or meta["stderr_dropped"] != 0):
            raise ValueError("incorrect capture result")
        command, stdin, stdout, stderr = map(int, (root / "wire").read_text().split())
        if min(command, stdin, stdout) <= 0 or stderr:
            raise ValueError("invalid capture traffic")
        return wall, cpu, (command, stdin, stdout + stderr)


def compare(builds, data):
    rows = {name: [] for name in builds}
    for trial in range(SAMPLES + 1):
        for name in reversed(builds) if trial % 2 else builds:
            result = sample(builds[name], data)
            if trial:
                rows[name].append(result)
    report = {}
    for name, samples in rows.items():
        wall, cpu, sizes = zip(*samples)
        if len(set(sizes)) != 1:
            raise ValueError("inconsistent wire size")
        cmd, stdin, reply = sizes[0]
        report[name] = dict(median_wall_ms=round(median(wall), 3), median_cpu_ms=round(median(cpu), 3),
                            command_bytes=cmd, stdin_bytes=stdin, response_bytes=reply,
                            wire_bytes=cmd + stdin + reply)
    report["wire_bytes_saved"] = report["baseline"]["wire_bytes"] - report["candidate"]["wire_bytes"]
    return report


if __name__ == "__main__":
    if sys.platform != "linux" or len(sys.argv) != 3:
        sys.exit("Linux usage: input_transfer_cost.py BASELINE CANDIDATE")
    os.umask(0o077)
    try:
        base, new = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
        if base.samefile(new):
            sys.exit("Use two distinct builds")
        builds = dict(baseline=base, candidate=new)
        binary = shake_256(b"stratopass-stdin").digest(SIZE)
        repeated = bytes(range(256)) * (SIZE // 256)
        split = SIZE * 7 // 8
        report = dict(transport="mock_ssh", samples=SAMPLES, input_bytes=SIZE, capture_bytes=64,
                      random=compare(builds, binary),
                      mixed=compare(builds, binary[:split] + repeated[split:]),
                      compressible=compare(builds, repeated))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError):
        sys.exit("SSH input benchmark failed")
    print(json.dumps(report, separators=(",", ":")))
    # Check deterministic byte counts only. CPU and wall time vary with runner load.
    for case, minimum in (("random", 300000), ("mixed", 140000), ("compressible", -512)):
        if report[case]["wire_bytes_saved"] < minimum:
            sys.exit(f"SSH input wire regression: {case}")
