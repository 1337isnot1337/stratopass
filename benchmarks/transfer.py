"""Compare 16 MiB SSH pushes offline on Linux against v0.3.1.

Both binaries send the same request. The receiver returns the bare digest to
v0.3.1 and prefixes it with "OK " for the candidate in either target mode.
Use --framed-baseline to compare two builds that both require the prefix.

Wall time and user plus system CPU time include the streaming Python receiver.
Before acknowledging the push, the receiver samples the native CLI's VmHWM
and rchar, excluding the receiver itself and later CLI work. Logical reads
include startup, configuration and all passes over the source, even cached
reads. They do not measure physical disk traffic. Missing rchar reports null.
Discard one warmup per binary and alternate order.
Fail after JSON output if the candidate's median peak RSS exceeds both
32,768 KiB and 80% of the baseline. With --account, skip this check since
only the candidate uses a temporary SSH account. Account creation is outside
the timed push.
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
try:
    with open(f"/proc/{pid}/io") as counters:
        rchar = int(dict(line.split(": ") for line in counters)["rchar"])
except (OSError, KeyError, ValueError):
    rchar = "-"
with open(os.environ["METRICS"], "x") as metrics:
    print(pid, rss, unit, rchar, file=metrics)
prefix = {"baseline": b"", "candidate": b"OK "}[os.environ["PUSH_ROLE"]]
sys.stdout.buffer.write(prefix + actual)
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


def environment(root, account):
    # Account mode must resolve its explicit mock binary without a PATH fallback.
    return dict(HOME=str(root), PATH=str(root / "empty" if account else root),
                STRATO_STATE=str(root / "state"), STRATO_ACCOUNTS=str(root / "accounts.json"),
                STRATO_CONFIG=str(root / "config.json"))


def sample(binary, root, expected, role, account=False):
    import resource

    metrics = root / "metrics"
    env = environment(root, account)
    env.update(DEST=DEST, SIZE=str(SIZE), EXPECTED=expected, METRICS=str(metrics), PUSH_ROLE=role)
    target = ["--account", "fixture"] if account else ["-w", "transfer.invalid"]
    args = [binary, "push", *target, "source.bin", DEST]
    # Samples run serially. Only the CLI and its receiver exit in this interval.
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    start = time.perf_counter()
    with subprocess.Popen(args, cwd=root, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as cli:
        out, err = cli.communicate()
    elapsed = (time.perf_counter() - start) * 1000
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = (after.ru_utime - before.ru_utime + after.ru_stime - before.ru_stime) * 1000
    if cli.returncode or err or out != (expected + "\n").encode():
        raise ValueError("unexpected push result")
    pid, rss, unit, rchar = metrics.read_text().split()
    metrics.unlink()
    if int(pid) != cli.pid or unit != "kB" or int(rss) <= 0:
        raise ValueError("invalid native CLI high-water mark")
    return elapsed, int(rss), cpu, None if rchar == "-" else int(rchar)


def compare(baseline, candidate, account=False, framed_baseline=False):
    paths = {"baseline": baseline, "candidate": candidate}
    modes = {"baseline": "workspace", "candidate": "account" if account else "workspace"}
    runs = {name: [] for name in paths}
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        expected = fixture(root)
        if account:
            subprocess.run([candidate, "accounts", "add", "fixture", "--provider", "ssh",
                            "-w", "transfer.invalid", "--bin", root / "ssh"],
                           cwd=root, env=environment(root, True), stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=10, check=True)
        for trial in range(SAMPLES + 1):
            for name in (reversed(paths) if trial % 2 else paths):
                # The fixture role selects only the acknowledgement format.
                role = "candidate" if framed_baseline else name
                result = sample(paths[name], root, expected, role, account=modes[name] == "account")
                if trial:
                    runs[name].append(result)
    report = dict(operation="push", transport="mock_ssh", samples=SAMPLES, file_bytes=SIZE)
    for name, rows in runs.items():
        wall, rss, cpu, reads = zip(*rows)
        report[name] = dict(target_mode=modes[name], median_wall_ms=round(median(wall), 3),
                            peak_rss_kib=max(rss), median_peak_rss_kib=median(rss),
                            median_cpu_ms=round(median(cpu), 3),
                            median_cli_rchar_bytes=median(reads) if None not in reads else None)
    return report


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # The default diagnostic echoes unrecognized arguments, including paths.
        self.exit(2, "Expected transfer.py BASELINE CANDIDATE [--account] [--framed-baseline]\n")


if __name__ == "__main__":
    parser = Parser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--account", action="store_true", help="push via a temporary account on the candidate")
    parser.add_argument("--framed-baseline", action="store_true", help="return OK plus the digest to both builds")
    args = parser.parse_args()
    if sys.platform != "linux":
        parser.exit(2, "Linux with procfs is required\n")
    try:
        report = compare(args.baseline.resolve(strict=True), args.candidate.resolve(strict=True),
                         args.account, args.framed_baseline)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        sys.exit("Transfer benchmark failed")
    print(json.dumps(report, separators=(",", ":")))
    if not args.account:
        baseline_rss = report["baseline"]["median_peak_rss_kib"]
        candidate_rss = report["candidate"]["median_peak_rss_kib"]
        if candidate_rss > 32768 and candidate_rss > 0.8 * baseline_rss:
            sys.exit("Push median peak RSS exceeds both 32768 KiB and 80% of the baseline")
