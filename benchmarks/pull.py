"""Compare 16 MiB SSH pulls offline on Linux against v0.3.1.

Wall and CPU time cover CLI launch through exit, including the mock SSH sender.
After flushing the last payload bytes and before exiting, the sender samples
the parent CLI's VmHWM. This excludes sender memory and later CLI allocations.
Fixture generation and verification are untimed. Discard one warmup per binary.
Fail after JSON output if the candidate's median peak RSS exceeds both
24,576 KiB and 80% of the baseline.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
from statistics import median
import sys
import tempfile
import time


SIZE = 16 * 1024 * 1024
SAMPLES = 3
SOURCE = "remote files/fixture's payload.bin"
SSH = r'''
import os
import sys

if sys.argv[-3:-1] != ["--", "transfer.invalid"]:
    sys.exit("unexpected SSH destination")
path = os.environ["SOURCE"].encode() + b"\0"
if sys.stdin.buffer.read(len(path) + 1) != path:
    sys.exit("incorrect pull request")

with open(os.environ["RESPONSE"], "rb") as response:
    for chunk in iter(lambda: response.read(65536), b""):
        sys.stdout.buffer.write(chunk)
sys.stdout.buffer.flush()
pid = os.getppid()
with open(f"/proc/{pid}/status") as status:
    _, rss, unit = next(line.split() for line in status if line.startswith("VmHWM:"))
with open(os.environ["METRICS"], "x") as metrics:
    print(pid, rss, unit, file=metrics)
'''


def fixture(root):
    ssh = root / "ssh"
    ssh.write_text(f"#!{sys.executable} -IS\n" + SSH)
    ssh.chmod(0o700)
    digest = hashlib.sha256()
    block = bytearray(range(256)) * 256
    with (root / "response").open("wb") as response:
        response.seek(64)  # The wire format starts with a hex digest.
        for offset in range(0, SIZE, len(block)):
            block[:4] = offset.to_bytes(4, "little")  # Detect reordered or repeated chunks.
            response.write(block)
            digest.update(block)
        response.seek(0)
        response.write(digest.hexdigest().encode())
    return digest.hexdigest()


def sample(binary, root, expected):
    dest = root / "download.bin"
    metrics = root / "metrics"
    # Only the mock SSH executable is on PATH.
    env = dict(HOME=str(root), PATH=str(root), TMPDIR=str(root), STRATO_STATE=str(root / "state"),
               SOURCE=SOURCE, RESPONSE=str(root / "response"), METRICS=str(metrics))
    args = [str(binary), "pull", "-w", "transfer.invalid", SOURCE, str(dest)]
    with tempfile.TemporaryFile(dir=root) as out, tempfile.TemporaryFile(dir=root) as err:
        actions = [(os.POSIX_SPAWN_OPEN, 0, os.devnull, os.O_RDONLY, 0),
                   (os.POSIX_SPAWN_DUP2, out.fileno(), 1),
                   (os.POSIX_SPAWN_DUP2, err.fileno(), 2)]
        start = time.perf_counter()
        pid = os.posix_spawn(args[0], args, env, file_actions=actions)
        _, status, usage = os.wait4(pid, 0)
        wall = (time.perf_counter() - start) * 1000
        cpu = (usage.ru_utime + usage.ru_stime) * 1000
        out.seek(0)
        reply = (expected + "\n").encode()
        if status or os.fstat(err.fileno()).st_size or out.read(len(reply) + 1) != reply:
            raise ValueError("unexpected pull result")

    parent, rss, unit = metrics.read_text().split()
    metrics.unlink()
    if int(parent) != pid or unit != "kB" or int(rss) <= 0:
        raise ValueError("invalid native CLI high-water mark")
    if dest.is_symlink() or not dest.is_file() or dest.stat().st_size != SIZE:
        raise ValueError("invalid download")
    digest = hashlib.sha256()
    with dest.open("rb") as saved:
        for chunk in iter(lambda: saved.read(65536), b""):
            digest.update(chunk)
    if digest.hexdigest() != expected:
        raise ValueError("incorrect download digest")
    dest.unlink()
    return wall, cpu, int(rss)


def compare(baseline, candidate):
    paths = {"baseline": baseline, "candidate": candidate}
    runs = {name: [] for name in paths}
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        expected = fixture(root)
        for trial in range(SAMPLES + 1):
            for name in (reversed(paths) if trial % 2 else paths):
                result = sample(paths[name], root, expected)
                if trial:
                    runs[name].append(result)
    report = dict(operation="pull", transport="mock_ssh", samples=SAMPLES, file_bytes=SIZE)
    for name, rows in runs.items():
        wall, cpu, rss = zip(*rows)
        report[name] = dict(median_wall_ms=round(median(wall), 3), median_cpu_ms=round(median(cpu), 3),
                            peak_rss_kib=max(rss), median_peak_rss_kib=median(rss))
    return report


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Expected pull.py BASELINE CANDIDATE\n")


if __name__ == "__main__":
    parser = Parser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    if sys.platform != "linux":
        parser.exit(2, "Linux with procfs is required\n")
    try:
        report = compare(args.baseline.resolve(strict=True), args.candidate.resolve(strict=True))
    except (OSError, RuntimeError, ValueError):
        sys.exit("Pull benchmark failed")
    print(json.dumps(report, separators=(",", ":")))
    baseline_rss = report["baseline"]["median_peak_rss_kib"]
    candidate_rss = report["candidate"]["median_peak_rss_kib"]
    if candidate_rss > 24576 and candidate_rss > 0.8 * baseline_rss:
        sys.exit("Pull median peak RSS exceeds both 24576 KiB and 80% of the baseline")
