"""Compare offline Linux batch script preflight against v0.3.1.

The CLI's rchar counts all logical read bytes, including the manifest and
startup reads. Report null if procfs does not expose the counter.
Wall time covers launch through exit. CPU sums user and system time from
wait4. Omit RSS because wait4 can include Python's memory before exec and
the exited process no longer exposes VmHWM in /proc/<pid>/status.
"""
import argparse
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import tempfile
import time


SIZE = 1024 * 1024
ROWS = 256
SAMPLES = 3


def rchar():
    try:
        data = Path("/proc/self/io").read_bytes()
        return int(dict(line.split(b": ") for line in data.splitlines())[b"rchar"]), len(data)
    except (OSError, KeyError, ValueError):
        return None, 0


def sample(binary, root, expected):
    env = dict(HOME=str(root), PATH=os.defpath, STRATO_STATE=str(root / "state"))
    args = [binary, "batch", "batch.json", "--dry-run", "--json"]
    # A regular file lets the CLI finish without blocking on a full stdout pipe.
    with tempfile.TemporaryFile() as output:
        start = time.perf_counter()
        with subprocess.Popen(args, cwd=root, env=env, stdin=subprocess.DEVNULL,
                              stdout=output, stderr=subprocess.STDOUT) as cli:
            # Stop the timer at exit, before reaping or reading counters.
            os.waitid(os.P_PID, cli.pid, os.WEXITED | os.WNOWAIT)
            wall = (time.perf_counter() - start) * 1000
            # Linux adds the child's I/O to ours at reap. The only other read
            # counted between snapshots is the first snapshot itself.
            before, overhead = rchar()
            _, status, usage = os.wait4(cli.pid, 0)
            after, _ = rchar()
            cli.returncode = os.waitstatus_to_exitcode(status)
            reads = None if before is None or after is None else after - before - overhead
        output.seek(0)
        if cli.returncode or json.load(output) != expected:
            raise ValueError(f"{binary} returned an unexpected batch plan (exit {cli.returncode})")
    if (root / "ran").exists() or (root / "state").exists():
        raise ValueError(f"{binary} executed a script or wrote job state during preflight")
    return wall, reads, (usage.ru_utime + usage.ru_stime) * 1000


def compare(paths):
    runs = {name: [] for name in paths}
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "script.sh").write_bytes(b': > "$HOME/ran"\n'.ljust(SIZE, b"#"))
        # Distinct timeouts detect duplicated or reordered plans for the same path.
        rows = [["--provider", "local", "--script", "script.sh", "--timeout", str(i)]
                for i in range(1, ROWS + 1)]
        (root / "batch.json").write_text(json.dumps(rows))
        expected = [dict(provider="local", mode="local", workspace="", timeout=i, tail=4096,
                         script=True, argc=0, state="planned", exit=None) for i in range(1, ROWS + 1)]
        for trial in range(SAMPLES + 1):
            for name in (reversed(paths) if trial % 2 else paths):
                result = sample(paths[name], root, expected)
                if trial:
                    runs[name].append(result)
    report = dict(samples=SAMPLES, rows=ROWS, script_bytes=SIZE)
    for name, samples in runs.items():
        wall, reads, cpu = zip(*samples)
        report[name] = dict(binary=str(paths[name]), median_wall_ms=round(median(wall), 3),
                            median_cpu_ms=round(median(cpu), 3),
                            median_cli_rchar_bytes=median(reads) if None not in reads else None)
    old, new = (report[k]["median_cli_rchar_bytes"] for k in ("baseline", "candidate"))
    if old and new and old >= ROWS * SIZE and new > 2 * SIZE + len(json.dumps(rows)):
        raise ValueError(f"repeated script read budget exceeded ({new} logical bytes)")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    paths = {name: path.resolve(strict=True) for name, path in vars(parser.parse_args()).items()}
    print(json.dumps(compare(paths), separators=(",", ":")))
