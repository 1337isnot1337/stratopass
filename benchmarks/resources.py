"""Compare absolute StratoPass executable paths offline on Linux, one JSON line each.

Pass the baseline first, then one or more distinct candidates. Regressions
fail the command after JSON output. Use --single for an ungated measurement.
Each case discards one warmup and times three whole CLI invocations, alternating
binary order. Batches use one worker. Filesystem speed and CI load affect timing.
Linux wait4 includes CPU from reaped descendants. Peak RSS is the largest
individual process high-water mark in KiB and can include memory inherited
before exec. A peak near the no-op control cannot distinguish CLI
memory from launcher overhead. Do not subtract the control or infer tree RSS.
History cases use GNU time, whose CPU counters have 10 ms resolution.
"""
import argparse
import json
import os
from pathlib import Path
import re
from statistics import median
import subprocess
import tempfile
import time


LOCAL = ["--provider", "local", "--timeout", "5", "--"]
TRUE = [*LOCAL, "/bin/true"]
SAMPLES = 3
COMMANDS = {"local_true": dict(count=1), "batch_dry_32": dict(count=32, dry=True),
            "batch_run_8": dict(count=8), "batch_mixed_32": dict(count=32, mixed=True)}
HISTORIES = {"stats": dict(count=5000), "stats_large": dict(count=20000, message_bytes=3072)}
# Fail only if both the multiplier and the absolute increase are exceeded.
# Time floors absorb scheduler noise. The RSS floor covers launcher variation.
GATES = {"median_wall_ms": (5, 250), "median_cpu_ms": (4, 100), "peak_rss_kib": (3, 16 * 1024)}


class CheckFailed(Exception):
    """Only include benchmark labels and counters in these public errors."""


def mixed_row(i):
    # Distinct bytes per job expose reordered results, truncated logs and stream mixing.
    tag = f"row-{i}"
    body = "x" * 8192
    # Different failures followed by successes exercise the batch's first-error status.
    code = i + 1 if i % 8 == 3 else 0
    script = r'''printf '%s\000%s\n' "$1" "$2"; printf 'diagnostic:%s\n' "$1" >&2; exit "$3"'''
    return ([*LOCAL, "/bin/sh", "-c", script, "sh", tag, body, str(code)], code,
            f"{tag}\0{body}\n".encode(), f"diagnostic:{tag}\n".encode())


def sample(binary, count, dry=False, mixed=False):
    with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        state = Path(tmp) / "state"
        env = {"HOME": tmp, "PATH": os.defpath, "STRATO_STATE": str(state)}
        rows = [mixed_row(i) for i in range(count)] if mixed else [(TRUE, 0, b"", b"")] * count
        expected_code = next((row[1] for row in rows if row[1]), 0)
        if count == 1:
            args = [binary, "run", "--json", *rows[0][0]]
        else:
            manifest = Path(tmp) / "batch.json"
            manifest.write_text(json.dumps([row[0] for row in rows]))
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

        actual_code = os.waitstatus_to_exitcode(status)
        error_bytes = err.seek(0, os.SEEK_END)
        if actual_code != expected_code or error_bytes:
            raise CheckFailed(f"{args[1]} exited {actual_code}, expected {expected_code}, "
                              f"{error_bytes} stderr bytes")
        out.seek(0)
        report = json.load(out)
        jobs = [report] if count == 1 else report
        if not isinstance(jobs, list) or len(jobs) != count:
            raise CheckFailed(f"expected {count} job records")
        if dry and (state / "jobs").exists():
            raise CheckFailed("dry run created job storage")
        if not dry and len({job["id"] for job in jobs}) != count:
            raise CheckFailed("duplicate job IDs")
        for index, (job, (_, code, stdout, stderr)) in enumerate(zip(jobs, rows), 1):
            expected_state = "planned" if dry else ("failed" if code else "done")
            valid_exit = job["exit"] is None if dry else type(job["exit"]) is int and job["exit"] == code
            if job["provider"] != "local" or job["state"] != expected_state or not valid_exit:
                raise CheckFailed(f"unexpected job result at row {index}")
            if not dry:
                for stream, expected in (("stdout", stdout), ("stderr", stderr)):
                    if (state / "jobs" / job["id"] / stream).read_bytes() != expected:
                        raise CheckFailed(f"incorrect {stream} at row {index}")
        return elapsed * 1000, (usage.ru_utime + usage.ru_stime) * 1000, usage.ru_maxrss


def summarize(samples):
    wall, cpu, rss = zip(*samples)
    return {"median_wall_ms": round(median(wall), 3), "median_cpu_ms": round(median(cpu), 3),
            "peak_rss_kib": max(rss), "wall_ms": [round(t, 3) for t in wall]}


def check_history(summary, count, failed):
    overall, providers = summary["overall"], summary["providers"]
    local = providers["local"]
    states = {"done": count - failed}
    if failed:
        states["failed"] = failed
    if (overall["jobs"] != count or overall["states"] != states or local["jobs"] != count - failed or
            local["wall_ms"]["total"] != count - failed or
            overall["success_wall_ms"]["total"] != count - failed or
            overall["wall_ms"]["total"] != count + 2 * failed):
        raise CheckFailed("incorrect history summary")
    if failed:
        agent = providers["codex-agent"]
        if (agent["jobs"] != failed or agent["states"] != {"failed": failed} or
                overall["error_wall_ms"]["total"] != 3 * failed or
                overall["input_tokens"]["unknown"] != count - failed or
                overall["input_tokens"]["total"] != 8192 * failed or
                overall["output_tokens"]["total"] != 37 * failed):
            raise CheckFailed("incorrect failure or usage totals")


def history(paths, count=5000, message_bytes=0):
    # GNU time forks after exec, avoiding the Python process's inherited RSS.
    with tempfile.TemporaryDirectory() as tmp:
        jobs = Path(tmp) / "jobs"
        jobs.mkdir(mode=0o700)
        metadata_bytes = 0
        for i in range(count):
            job = jobs / f"{i:016x}"
            job.mkdir(mode=0o700)
            record = dict(id=job.name, provider="local", state="done", exit=0,
                          created_ms=i, started_ms=i+1, finished_ms=i+2)
            # Mix small successes with larger diagnostics to catch retaining all metadata.
            if message_bytes and i % 2:
                record.update(provider="codex-agent", state="failed", exit=7, finished_ms=i+4,
                              message=job.name.ljust(message_bytes, "x"),
                              usage={"input_tokens": 8192, "output_tokens": 37})
            metadata_bytes += (job / "meta.json").write_bytes(json.dumps(record).encode())
        metrics = Path(tmp) / "rss"
        env = {"HOME": tmp, "STRATO_STATE": tmp, "PATH": os.defpath}
        runs = [[] for _ in paths]
        for trial in range(SAMPLES + 1):
            order = range(len(paths))
            for i in (reversed(order) if trial % 2 else order):
                start = time.perf_counter()
                output = subprocess.check_output(["/usr/bin/time", "-f", "%M %U %S", "-o", str(metrics),
                                                  paths[i], "stats", "--json"], env=env,
                                                 stderr=subprocess.DEVNULL, timeout=60)
                elapsed = 1000 * (time.perf_counter() - start)
                check_history(json.loads(output), count, count // 2 if message_bytes else 0)
                rss, user, system = metrics.read_text().split()
                if trial:
                    runs[i].append((elapsed, 1000 * (float(user) + float(system)), int(rss)))
        return [dict(summarize(run), records=count, metadata_bytes=metadata_bytes) for run in runs]


def comparison(baseline, candidate):
    checks = {}
    for name in (*COMMANDS, *HISTORIES):
        for metric, (factor, increase) in GATES.items():
            old, new = baseline[name][metric], candidate[name][metric]
            limit = round(max(old * factor, old + increase), 3)
            checks[f"{name}.{metric}"] = {
                "baseline": old, "candidate": new, "ratio": round(new / old, 3) if old else None,
                "limit": limit, "passed": new <= limit,
            }
    return {"baseline_version": baseline["version"], "candidate_version": candidate["version"],
            "passed": all(check["passed"] for check in checks.values()), "checks": checks}


def version(binary):
    output = subprocess.check_output([binary, "--version"], env={"PATH": os.defpath},
                                     stderr=subprocess.DEVNULL, text=True, timeout=10)
    match = re.fullmatch(r"stratopass ([0-9]+\.[0-9]+\.[0-9]+)\n?", output)
    if not match:
        raise CheckFailed("unexpected version output")
    return match[1]


def compare(paths):
    # Reject aliases of the same executable before even the version probes.
    files = {(st.st_dev, st.st_ino) for st in map(os.stat, paths)}
    if len(files) != len(paths):
        raise CheckFailed("supply distinct executables")
    first = "single" if len(paths) == 1 else "baseline"
    reports = [{"binary": f"candidate-{i}" if i else first, "role": "candidate" if i else first,
                "version": version(path), "samples": SAMPLES} for i, path in enumerate(paths)]
    for name, options in COMMANDS.items():
        runs = [[] for _ in paths]
        order = range(len(paths))
        for trial in range(SAMPLES + 1):
            for i in (reversed(order) if trial % 2 else order):
                result = sample(paths[i], **options)
                if trial:
                    runs[i].append(result)
        # Measure the same Python launcher's RSS floor outside the timed runs.
        actions = [(os.POSIX_SPAWN_OPEN, fd, os.devnull, os.O_WRONLY, 0) for fd in (1, 2)]
        pid = os.posix_spawn("/bin/true", ["/bin/true"], {}, file_actions=actions)
        _, status, control = os.wait4(pid, 0)
        if status:
            raise CheckFailed(f"control failed (wait status {status})")
        for report, samples in zip(reports, runs):
            report[name] = dict(summarize(samples), control_peak_rss_kib=control.ru_maxrss)
    for name, options in HISTORIES.items():
        for report, measurements in zip(reports, history(paths, **options)):
            report[name] = measurements
    for candidate in reports[1:]:
        candidate["comparison"] = comparison(reports[0], candidate)
    return reports


if __name__ == "__main__":
    parser = argparse.ArgumentParser(prog="resources.py", description=__doc__,
                                     allow_abbrev=False, exit_on_error=False)
    parser.add_argument("--single", action="store_true", help="measure one executable without comparisons")
    parser.add_argument("binaries", nargs="+", help="absolute executable paths, baseline first")
    try:
        args, extra = parser.parse_known_args()
    except argparse.ArgumentError:
        parser.error("invalid arguments")
    if extra:
        parser.error("unexpected arguments")
    paths = args.binaries
    if args.single and len(paths) != 1:
        parser.error("--single requires exactly one executable")
    if not args.single and len(paths) < 2:
        parser.error("comparison requires a baseline and at least one candidate")
    if not all(os.path.isabs(path) for path in paths):
        parser.error("supply absolute executable paths")
    try:
        reports = compare(paths)
    except Exception as error:
        # OS, subprocess and parsing errors can include paths, argv or captured data.
        reason = str(error) if isinstance(error, CheckFailed) else type(error).__name__
        raise SystemExit(f"Resource benchmark failed ({reason})") from None
    for report in reports:
        print(json.dumps(report, separators=(",", ":")))
    if any(not report["comparison"]["passed"] for report in reports[1:]):
        raise SystemExit(1)
