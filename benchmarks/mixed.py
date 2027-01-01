"""Offline Linux replay of a synthetic, completed job history.

Compare v0.3.6 single waits with grouped waits amid health and log queries.
Wall time includes CLI startup and Python pipe capture. Linux rchar counts
logical reads including loader traffic, excluding the runner's capture reads.
Disk figures cover regular state files. Timing and I/O are descriptive.
"""
import json
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
import time


SAMPLES = 3
TAIL = 512
SIZES = (0, 71, 511, 512, 513, 4096, 65536, 1048576)
SHAPES = (("done", 0), ("failed", 23), ("done", 0), ("cancelled", None),
          ("failed", 125), ("unknown", None), ("blocked", None), ("failed", 124)) + (("done", 0),) * 8
JOBS = len(SHAPES) * len(SIZES)
HEALTH = (b"overall jobs=128 success=80 program_failed=16 possible_timeout=8 "
          b"blocked=8 unknown=8 cancelled=8 truncated=8\n")


def seed(root):
    jobs = root / "jobs"
    jobs.mkdir(mode=0o700)
    now = time.time_ns() // 1_000_000 - 1000
    waits, logs = [], []
    for i, (state, code) in enumerate(SHAPES * len(SIZES)):
        group, slot = divmod(i, len(SHAPES))
        job = f"{(37 * i + 1) % JOBS:016x}"  # Query out of ID order.
        folder = jobs / job
        folder.mkdir(mode=0o700)
        (folder / "worker.lock").touch(mode=0o600)
        row = dict(id=job, provider="local", state=state, exit=code,
                   created_ms=now + i, finished_ms=now + i + 1)
        line = f"{state}\t{code if code is not None else '-'}"
        if slot == 2:
            row.update(stdout_dropped=4096, stderr_dropped=0)
            line += "\t4096\t0"
        (folder / "meta.json").write_text(json.dumps(row, separators=(",", ":")) + "\n", encoding="ascii")
        status = code if code is not None else (130 if state == "cancelled" else 125)
        waits.append((job, status, (line + "\n").encode("ascii")))

        # Alternate successful and failed jobs. Probe both sides of the tail boundary.
        read_logs = slot == group % 2
        sizes = (64, 0) if code is not None else (0, 0)
        if read_logs:
            sizes = (SIZES[group], SIZES[-1 - group])
        tails = []
        for stream, size in zip(("stdout", "stderr"), sizes):
            suffix = f"{stream}-{i}".encode("ascii") + b"\0\xff\n"
            data = suffix.rjust(size, b".") if size else b""
            (folder / stream).write_bytes(data)
            tails.append(data[-TAIL:])
        if read_logs:
            logs.append((["logs", job, "--tail", str(TAIL)], 0, *tails))

    health = (["health", "--brief"], 0, HEALTH, b"")
    separate = [(["wait", job, "--brief"], status, line, b"") for job, status, line in waits]
    ids, statuses, lines = zip(*waits)
    grouped = (["wait", *ids, "--brief"], next(s for s in statuses if s), b"".join(lines), b"")
    return [health, *separate, *logs], [health, grouped, *logs]


def snapshot(root):
    files = {}
    for path in root.rglob("*"):
        if path.is_file():
            info = path.stat()
            files[path] = (info.st_size, info.st_blocks * 512, info.st_ctime_ns, info.st_ino)
    return files


def rchar():
    try:
        data = Path("/proc/self/io").read_bytes()
        return int(dict(line.split(b": ") for line in data.splitlines())[b"rchar"]), len(data)
    except (OSError, KeyError, ValueError):
        return None, 0


def replay(name, binary, calls, options):
    before, overhead = rchar()
    start = time.perf_counter()
    results = [subprocess.run([binary, *args], timeout=5, **options) for args, *_ in calls]
    wall_ms = (time.perf_counter() - start) * 1000
    after, _ = rchar()
    captured = 0
    for result, (args, status, out, err) in zip(results, calls):
        if (result.returncode, result.stdout, result.stderr) != (status, out, err):
            raise SystemExit(f"unexpected {name} {args[0]} exit or output in mixed replay")
        captured += len(out) + len(err)
    # Reaped child reads accrue to the parent. Exclude the first procfs read
    # and the bytes Python consumed from both pipes during the timed interval.
    reads = None if before is None or after is None else after - before - overhead - captured
    return wall_ms, reads


def main():
    if len(sys.argv) != 3 or not sys.platform.startswith("linux"):
        raise SystemExit("Linux usage: mixed.py V036 CANDIDATE")
    prior, candidate = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
    if prior.samefile(candidate):
        raise SystemExit("expected distinct prior and candidate executables")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        env = dict(HOME=tmp, PATH=tmp, TMPDIR=tmp, STRATO_STATE=str(root))
        options = dict(env=env, cwd=root, stdin=subprocess.DEVNULL, capture_output=True)
        separate, grouped = seed(root)
        files = snapshot(root)
        cases = {"v036": (prior, separate), "candidate": (candidate, grouped)}
        samples = {name: [] for name in cases}
        for trial in range(SAMPLES + 1):
            for name in (reversed(cases) if trial % 2 else cases):
                result = replay(name, *cases[name], options)
                if snapshot(root) != files:
                    raise SystemExit(f"{name} mixed replay changed saved files")
                if trial:
                    samples[name].append(result)

        report = dict(jobs=JOBS, log_reads=len(SIZES), tail_bytes_per_stream=TAIL,
                      samples=SAMPLES, state_file_bytes=sum(v[0] for v in files.values()),
                      allocated_file_bytes=sum(v[1] for v in files.values()), state_files_unchanged=True)
        for name, (_, calls) in cases.items():
            wall, reads = zip(*samples[name])
            report[name] = dict(invocations=len(calls), median_wall_ms=round(median(wall), 3),
                                median_rchar_bytes=median(reads) if None not in reads else None,
                                stdout_bytes=sum(len(out) for _, _, out, _ in calls),
                                stderr_bytes=sum(len(err) for _, _, _, err in calls))
        print(json.dumps(report))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("mixed replay setup or execution failed") from None
