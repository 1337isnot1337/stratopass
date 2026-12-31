"""Compare 16 MiB SSH pushes offline on Linux, with no performance thresholds.

Wall time includes the streaming Python receiver. It reads the native CLI's
VmHWM just before acknowledging the push, excluding its own memory and any
later CLI allocations. Discard one warmup per binary and alternate order.
"""
import argparse
import hashlib
import json
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
import time


SIZE = 16 * 1024 * 1024
SAMPLES = 3
DEST = "remote files/fixture's payload.bin"
SSH = r'''
import hashlib
import os
import sys

if sys.argv[-3:-1] != ["--", "transfer.invalid"]:
    sys.exit("unexpected SSH destination")
stream = sys.stdin.buffer
path = os.environ["DEST"].encode() + b"\0"
if stream.read(len(path)) != path:
    sys.exit("incorrect remote path")
claimed = stream.read(64)
digest = hashlib.sha256()
size = 0
for chunk in iter(lambda: stream.read(65536), b""):
    digest.update(chunk)
    size += len(chunk)
actual = digest.hexdigest().encode()
if size != int(os.environ["SIZE"]) or actual != claimed or actual != os.environ["EXPECTED"].encode():
    sys.exit("incorrect push payload")

pid = os.getppid()
with open(f"/proc/{pid}/status") as status:
    _, rss, unit = next(line.split() for line in status if line.startswith("VmHWM:"))
with open(os.environ["METRICS"], "x") as metrics:
    print(pid, rss, unit, file=metrics)
sys.stdout.buffer.write(actual)
'''


def fixture(root):
    ssh = root / "ssh"
    ssh.write_text(f"#!{sys.executable} -IS\n" + SSH)
    ssh.chmod(0o700)
    digest = hashlib.sha256()
    block = bytearray(range(256)) * 256
    with (root / "source.bin").open("wb") as source:
        for offset in range(0, SIZE, len(block)):
            block[:4] = offset.to_bytes(4, "little")  # Detect reordered or repeated chunks.
            source.write(block)
            digest.update(block)
    return digest.hexdigest()


def sample(binary, root, expected):
    metrics = root / "metrics"
    env = dict(HOME=str(root), PATH=str(root), STRATO_STATE=str(root / "state"),
               DEST=DEST, SIZE=str(SIZE), EXPECTED=expected, METRICS=str(metrics))
    args = [binary, "push", "-w", "transfer.invalid", "source.bin", DEST]
    start = time.perf_counter()
    with subprocess.Popen(args, cwd=root, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as cli:
        out, err = cli.communicate()
    elapsed = (time.perf_counter() - start) * 1000
    if cli.returncode or err or out != (expected + "\n").encode():
        raise ValueError(f"{binary}: unexpected push result (exit {cli.returncode})")
    pid, rss, unit = metrics.read_text().split()
    metrics.unlink()
    if int(pid) != cli.pid or unit != "kB" or int(rss) <= 0:
        raise ValueError(f"{binary}: invalid native CLI high-water mark")
    return elapsed, int(rss)


def compare(baseline, candidate):
    paths = {"baseline": baseline, "candidate": candidate}
    runs = {name: [] for name in paths}
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        expected = fixture(root)
        for trial in range(SAMPLES + 1):
            for name in (reversed(paths) if trial % 2 else paths):
                result = sample(paths[name], root, expected)
                if trial:
                    runs[name].append(result)
    report = dict(samples=SAMPLES, file_bytes=SIZE)
    for name, rows in runs.items():
        wall, rss = zip(*rows)
        report[name] = dict(binary=str(paths[name]), median_wall_ms=round(median(wall), 3),
                            peak_rss_kib=max(rss), median_peak_rss_kib=median(rss))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    if sys.platform != "linux":
        parser.error("Linux with /proc is required")
    report = compare(args.baseline.resolve(strict=True), args.candidate.resolve(strict=True))
    print(json.dumps(report, separators=(",", ":")))
