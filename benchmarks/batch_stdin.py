"""Run batch_stdin.py CLI to measure offline 256-row --stdin preflight.

Both layouts reference 4 MiB. Each has a matching empty-file control to
subtract startup, manifest and JSON pipe reads from Linux rchar. Expect
the aggregate bytes of one read per distinct path in each measured pair.
Wall and child CPU include the whole CLI invocation. Unavailable counters
are null. No jobs are dispatched.
"""
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
import time

if os.name == "posix":
    import resource


ROWS, SIZE, SAMPLES = 256, 16 * 1024, 3


def rchar():
    if sys.platform == "linux":
        try:
            data = Path("/proc/self/io").read_bytes()
            return int(dict(line.split(b": ") for line in data.splitlines())[b"rchar"]), len(data)
        except (OSError, KeyError, ValueError):
            pass
    return None, 0


def cpu_ms():
    if os.name == "posix":
        usage = resource.getrusage(resource.RUSAGE_CHILDREN)
        return (usage.ru_utime + usage.ru_stime) * 1000


def sample(cli, root, expected):
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH")
           if k in os.environ}
    env.update(HOME=str(root), PATH=str(root), STRATO_STATE=str(root / "state"))
    # Linux adds child I/O on reap. Remove our first counter read too.
    before, overhead = rchar()
    cpu = cpu_ms()
    start = time.perf_counter()
    args = [cli, "batch", "batch.json", "--jobs", "1", "--dry-run", "--json"]
    result = subprocess.run(args, cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
    wall = (time.perf_counter() - start) * 1000
    elapsed_cpu = None if cpu is None else cpu_ms() - cpu
    after, _ = rchar()
    if result.returncode or result.stderr or result.stdout != expected or (root / "state").exists():
        raise ValueError("unexpected preflight result")
    reads = None if before is None or after is None else after - before - overhead
    return wall, elapsed_cpu, reads


def measure(cli, files):
    paths = [f"input-{i:03}.bin" for i in range(files)]
    rows = [["--provider", "local", "--timeout", str(i + 1), "--stdin", paths[i % files],
             "--", "never-run"] for i in range(ROWS)]
    plan = [dict(provider="local", mode="local", workspace="", timeout=i + 1, tail=4096,
                 script=False, argc=1, state="planned", exit=None) for i in range(ROWS)]
    expected = json.dumps(plan, sort_keys=True, separators=(",", ":")).encode() + b"\n"
    runs = {"empty": [], "filled": []}
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        for case in runs:
            folder = root / case
            folder.mkdir()
            (folder / "batch.json").write_bytes(json.dumps(rows).encode())
            for i, path in enumerate(paths):
                (folder / path).write_bytes(bytes([i]) * SIZE if case == "filled" else b"")
        for trial in range(SAMPLES + 1):
            for case in reversed(runs) if trial % 2 else runs:
                probe = sample(cli, root / case, expected)
                if trial:
                    runs[case].append(probe)

    report = dict(distinct_paths=files, unique_input_bytes=files * SIZE)
    for case, probes in runs.items():
        wall, cpu, _ = zip(*probes)
        report[case] = dict(median_wall_ms=round(median(wall), 3),
                            median_cpu_ms=None if None in cpu else round(median(cpu), 3))
    deltas = [None if a[2] is None or b[2] is None else b[2] - a[2]
              for a, b in zip(runs["empty"], runs["filled"])]
    report["input_rchar_bytes"] = deltas
    report["one_read_budget_met"] = None if None in deltas else True
    if any(n != files * SIZE for n in deltas if n is not None):
        report["one_read_budget_met"] = False
    return report


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: batch_stdin.py CLI")
    try:
        cli = Path(sys.argv[1]).resolve(strict=True)
        layouts = [measure(cli, count) for count in (1, ROWS)]
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception:
        sys.exit("batch stdin preflight failed")
    print(json.dumps(dict(rows=ROWS, samples=SAMPLES, bytes_per_row=SIZE,
                          referenced_input_bytes=ROWS * SIZE, layouts=layouts), separators=(",", ":")))
    sys.exit(1 if any(row["one_read_budget_met"] is False for row in layouts) else 0)
