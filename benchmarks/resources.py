"""Compare absolute StratoPass executable paths offline on Linux, one JSON line each.

Each case discards one warmup and times three whole CLI invocations, alternating
binary order. Batches use one worker. Filesystem speed and CI load affect timing.
Linux wait4 includes CPU from reaped descendants. Peak RSS is the largest
individual process high-water mark in KiB and can include memory inherited
before exec. A peak near the bare /bin/true control cannot distinguish CLI
memory from launcher overhead. Do not subtract the control or infer tree RSS.
"""
import argparse
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import tempfile
import time


TRUE = ["--provider", "local", "--timeout", "5", "--", "/bin/true"]
SAMPLES = 3


def sample(binary, count, dry):
    with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        state = Path(tmp) / "state"
        env = {"HOME": tmp, "PATH": os.defpath, "STRATO_STATE": str(state)}
        if count == 1:
            args = [binary, "run", "--json", *TRUE]
        else:
            manifest = Path(tmp) / "batch.json"
            manifest.write_text(json.dumps([TRUE] * count))
            args = [binary, "batch", str(manifest), "--jobs", "1", "--json"]
            if dry:
                args.append("--dry-run")

        # A fresh child and wait4 isolate each sample's peak from earlier runs.
        actions = [(os.POSIX_SPAWN_OPEN, 0, os.devnull, os.O_RDONLY, 0),
                   (os.POSIX_SPAWN_DUP2, out.fileno(), 1),
                   (os.POSIX_SPAWN_DUP2, err.fileno(), 2)]
        start = time.perf_counter()
        pid = os.posix_spawn(binary, args, env, file_actions=actions)
        _, status, usage = os.wait4(pid, 0)
        elapsed = time.perf_counter() - start

        if status or err.seek(0, os.SEEK_END):
            err.seek(0)
            raise RuntimeError(f"{binary} {args[1]} failed (wait status {status}): {err.read(512)!r}")
        out.seek(0)
        report = json.load(out)
        jobs = [report] if count == 1 else report
        if not isinstance(jobs, list) or len(jobs) != count:
            raise ValueError(f"{binary} expected {count} job records")
        for job in jobs:
            valid_exit = job["exit"] is None if dry else type(job["exit"]) is int and job["exit"] == 0
            if job["provider"] != "local" or job["state"] != ("planned" if dry else "done") or not valid_exit:
                raise ValueError(f"{binary} unexpected job result: {job}")
        if dry and (state / "jobs").exists():
            raise ValueError(f"{binary} dry run created job storage")
        if not dry:
            if len({job["id"] for job in jobs}) != count:
                raise ValueError(f"{binary} duplicate job IDs")
            for job in jobs:
                for stream in ("stdout", "stderr"):
                    if (state / "jobs" / job["id"] / stream).stat().st_size:
                        raise ValueError(f"{binary} unexpected /bin/true output")
        return elapsed * 1000, (usage.ru_utime + usage.ru_stime) * 1000, usage.ru_maxrss


def summarize(samples):
    wall, cpu, rss = zip(*samples)
    return {"median_wall_ms": round(median(wall), 3), "median_cpu_ms": round(median(cpu), 3),
            "peak_rss_kib": max(rss), "wall_ms": [round(t, 3) for t in wall]}


def history(paths, count=5000):
    # GNU time forks after exec, avoiding the Python process's inherited RSS.
    with tempfile.TemporaryDirectory() as tmp:
        jobs = Path(tmp) / "jobs"
        jobs.mkdir(mode=0o700)
        for i in range(count):
            job = jobs / f"{i:016x}"
            job.mkdir(mode=0o700)
            record = dict(id=job.name, provider="local", state="done", exit=0,
                          created_ms=i, started_ms=i+1, finished_ms=i+2)
            (job / "meta.json").write_text(json.dumps(record))
        metrics = Path(tmp) / "rss"
        env = {"HOME": tmp, "STRATO_STATE": tmp, "PATH": os.defpath}
        runs = [[] for _ in paths]
        for trial in range(SAMPLES + 1):
            order = range(len(paths))
            for i in (reversed(order) if trial % 2 else order):
                start = time.perf_counter()
                output = subprocess.check_output(["/usr/bin/time", "-f", "%M", "-o", str(metrics),
                                                  paths[i], "stats", "--json"], env=env, timeout=60)
                elapsed = 1000 * (time.perf_counter() - start)
                summary = json.loads(output)
                if (summary["overall"]["jobs"] != count or
                        summary["providers"]["local"]["wall_ms"]["total"] != count):
                    raise ValueError("incorrect history summary")
                if trial:
                    runs[i].append((elapsed, int(metrics.read_text())))
        for run in runs:
            yield {"records": count, "median_wall_ms": round(median(t for t, _ in run), 3),
                   "peak_rss_kib": max(rss for _, rss in run)}


def compare(paths):
    reports = [{"binary": path, "samples": SAMPLES} for path in paths]
    for name, count, dry in (("local_true", 1, False), ("batch_dry_32", 32, True),
                             ("batch_run_8", 8, False)):
        runs = [[] for _ in paths]
        order = range(len(paths))
        for trial in range(SAMPLES + 1):
            for i in (reversed(order) if trial % 2 else order):
                result = sample(paths[i], count, dry)
                if trial:
                    runs[i].append(result)
        # Measure the same Python launcher's RSS floor outside the timed runs.
        pid = os.posix_spawn("/bin/true", ["/bin/true"], {})
        _, status, control = os.wait4(pid, 0)
        if status:
            raise RuntimeError(f"/bin/true control failed (wait status {status})")
        for report, samples in zip(reports, runs):
            report[name] = dict(summarize(samples), control_peak_rss_kib=control.ru_maxrss)
    for report, measurements in zip(reports, history(paths)):
        report["stats"] = measurements
    return reports


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binaries", nargs="+")
    paths = parser.parse_args().binaries
    if not all(os.path.isabs(path) for path in paths):
        parser.error("supply absolute executable paths")
    for report in compare(paths):
        print(json.dumps(report, separators=(",", ":")))
