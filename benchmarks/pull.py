"""Compare 16 MiB SSH pulls offline on Linux against v0.3.1.

The first binary (v0.3.1) receives a 64-byte lowercase hexadecimal SHA-256
digest before the payload. The second receives the same digest after it.
Both send the same NUL-terminated source path.

Wall time, wait4 user and system CPU totals and Linux logical I/O cover the
CLI and its mock SSH sender through exit, including final publication.
The rchar and wchar counters include startup, file and pipe I/O, so the same
payload can count more than once. Report null if a counter is unavailable
in any measured trial. These counters are informational only.

After flushing the full response and before exiting, the sender samples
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
    with (root / "baseline").open("wb") as baseline, (root / "candidate").open("wb") as candidate:
        baseline.seek(64)
        for offset in range(0, SIZE, len(block)):
            block[:4] = offset.to_bytes(4, "little")  # Detect reordered or repeated chunks.
            baseline.write(block)
            candidate.write(block)
            digest.update(block)
        expected = digest.hexdigest()
        baseline.seek(0)
        baseline.write(expected.encode("ascii"))
        candidate.write(expected.encode("ascii"))
    return expected


def io_snapshot():
    try:
        data = Path("/proc/self/io").read_bytes()
        fields = dict(line.split(b": ") for line in data.splitlines())
        return int(fields[b"rchar"]), int(fields[b"wchar"]), len(data)
    except (OSError, KeyError, ValueError):
        return None, None, 0


def sample(binary, root, expected, role):
    dest = root / "download.bin"
    metrics = root / "metrics"
    # Only the mock SSH executable is on PATH.
    env = dict(HOME=str(root), PATH=str(root), TMPDIR=str(root), STRATO_STATE=str(root / "state"),
               SOURCE=SOURCE, RESPONSE=str(root / role), METRICS=str(metrics))
    args = [str(binary), "pull", "-w", "transfer.invalid", SOURCE, str(dest)]
    with tempfile.TemporaryFile(dir=root) as out, tempfile.TemporaryFile(dir=root) as err:
        actions = [(os.POSIX_SPAWN_OPEN, 0, os.devnull, os.O_RDONLY, 0),
                   (os.POSIX_SPAWN_DUP2, out.fileno(), 1),
                   (os.POSIX_SPAWN_DUP2, err.fileno(), 2)]
        start = time.perf_counter()
        pid = os.posix_spawn(args[0], args, env, file_actions=actions)
        os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT)
        wall = (time.perf_counter() - start) * 1000
        # Linux adds child I/O to our counters at reap. Subtract the bytes
        # read by the first snapshot itself and keep verification outside.
        r0, w0, overhead = io_snapshot()
        _, status, usage = os.wait4(pid, 0)
        r1, w1, _ = io_snapshot()
        reads = r1 - r0 - overhead if r0 is not None and r1 is not None else None
        writes = w1 - w0 if w0 is not None and w1 is not None else None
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
    return wall, cpu, int(rss), reads, writes


def compare(baseline, candidate):
    paths = {"baseline": baseline, "candidate": candidate}
    runs = {name: [] for name in paths}
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        expected = fixture(root)
        for trial in range(SAMPLES + 1):
            for name in (reversed(paths) if trial % 2 else paths):
                result = sample(paths[name], root, expected, name)
                if trial:
                    runs[name].append(result)
    report = dict(operation="pull", transport="mock_ssh", samples=SAMPLES, file_bytes=SIZE)
    for name, rows in runs.items():
        wall, cpu, rss, reads, writes = zip(*rows)
        report[name] = dict(median_wall_ms=round(median(wall), 3), median_cpu_ms=round(median(cpu), 3),
                            peak_rss_kib=max(rss), median_peak_rss_kib=median(rss),
                            median_cli_rchar_bytes=median(reads) if None not in reads else None,
                            median_cli_wchar_bytes=median(writes) if None not in writes else None)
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
