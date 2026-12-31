"""Compare baseline and candidate list output offline on Linux.

Check full JSON listings and the candidate's ten newest rows byte for byte.
Discard one warmup per command, then rotate the order over three rounds.
GNU time measures CLI peak RSS. Deltas subtract the baseline's full-list peak.
Wall time, user plus system CPU time and logical read bytes (rchar) cover
both the CLI and its GNU time launcher.
Report null if procfs does not expose rchar. Require exact output and more
than 99% fewer bytes for the limited listing. With --large, also check full
text listings against a baseline that retains diagnostics and buffers JSON
(e.g. v0.3.1). Require at least 8 MiB lower median peak RSS for each full
listing format with 4 KiB diagnostics on every job.
"""

import argparse
import json
import os
from pathlib import Path
from statistics import median
import tempfile
import time


JOBS = 5000
LIMIT = 10
SAMPLES = 3
MESSAGE_BYTES = 4096
MIN_SAVINGS_KIB = 8192


class HistoryError(Exception):
    """Benchmark checks whose messages are safe to display."""


def seed(root, large=False):
    jobs = root / "jobs"
    jobs.mkdir(mode=0o700)
    records = []
    for i in range(JOBS):
        directory = jobs / f"{i:016x}"
        directory.mkdir(mode=0o700)
        # Fixed Unix milliseconds with unique times out of ID and insertion order.
        created = 1_700_000_000_000 + (i * 7919) % JOBS
        row = dict(id=directory.name, provider="local", state="done", exit=0,
                   created_ms=created, started_ms=created + 1, finished_ms=created + 2)
        if large:
            row.update(state="failed", exit=1, message=directory.name.ljust(MESSAGE_BYTES, "x"))
        (directory / "meta.json").write_text(json.dumps(row), encoding="utf-8")
        records.append(row)
    return sorted(records, key=lambda row: row["created_ms"], reverse=True)


def listing(rows):
    # These synthetic records contain only ASCII strings and integers.
    return json.dumps(rows, sort_keys=True, separators=(",", ":")).encode("ascii") + b"\n"


def text_listing(rows):
    return "".join(f"{row['id']}\t{row['provider']}\t{row['state']}\t{row['exit']}\n"
                   for row in rows).encode("ascii")


def rchar():
    try:
        data = Path("/proc/self/io").read_bytes()
        return int(dict(line.split(b": ") for line in data.splitlines())[b"rchar"]), len(data)
    except (OSError, KeyError, ValueError):
        return None, 0


def measure(args, env, expected):
    # GNU time forks after exec, keeping the Python heap out of the CLI's RSS.
    # wait4 includes the reaped CLI's CPU without GNU time's 10 ms rounding.
    metrics = Path(env["STRATO_STATE"]) / "rss"
    command = ["/usr/bin/time", "-f", "%M", "-o", str(metrics), *args]
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        actions = [(os.POSIX_SPAWN_OPEN, 0, os.devnull, os.O_RDONLY, 0),
                   (os.POSIX_SPAWN_DUP2, out.fileno(), 1),
                   (os.POSIX_SPAWN_DUP2, err.fileno(), 2)]
        # Linux adds reaped child I/O to ours. Exclude the first counter read
        # and take the second snapshot before reading any output or RSS data.
        before, overhead = rchar()
        start = time.perf_counter()
        pid = os.posix_spawn(command[0], command, env, file_actions=actions)
        _, status, usage = os.wait4(pid, 0)
        wall_ms = (time.perf_counter() - start) * 1000
        after, _ = rchar()
        reads = None if before is None or after is None else after - before - overhead
        if status or err.seek(0, os.SEEK_END):
            raise HistoryError(f"list failed or wrote stderr (exit {os.waitstatus_to_exitcode(status)})")
        out.seek(0)
        output = out.read()
        if output != expected:
            format_name = "JSON" if "--json" in args else "text"
            raise HistoryError(f"list output differs from the expected newest-first {format_name}")
        return wall_ms, (usage.ru_utime + usage.ru_stime) * 1000, int(metrics.read_text()), len(output), reads


def summarize(samples, large=False):
    wall, cpu, rss, sizes, reads = zip(*samples)
    if len(set(sizes)) != 1:
        raise HistoryError("list output size varied across identical requests")
    result = dict(median_wall_ms=round(median(wall), 3),
                  median_cli_and_launcher_cpu_ms=round(median(cpu), 3),
                  peak_rss_kib=max(rss), output_bytes=sizes[0],
                  median_cli_and_launcher_rchar_bytes=median(reads) if None not in reads else None)
    if large:
        result["median_peak_rss_kib"] = median(rss)
    return result


def compare(baseline, candidate, large=False):
    with tempfile.TemporaryDirectory() as tmp:
        env = {"HOME": tmp, "STRATO_STATE": tmp, "PATH": os.defpath}
        history = seed(Path(tmp), large)
        full_json = listing(history)
        cases = [
            ("baseline_unbounded", [baseline, "list", "--json"], full_json),
            ("candidate_unbounded", [candidate, "list", "--json"], full_json),
            ("candidate_limited", [candidate, "list", "--limit", str(LIMIT), "--json"], listing(history[:LIMIT])),
        ]
        if large:
            full_text = text_listing(history)
            cases.extend([
                ("baseline_text", [baseline, "list"], full_text),
                ("candidate_text", [candidate, "list"], full_text),
            ])
        samples = {name: [] for name, _, _ in cases}
        for trial in range(SAMPLES + 1):
            for name, args, expected in cases:
                result = measure(args, env, expected)
                if trial:
                    samples[name].append(result)
            cases = cases[1:] + cases[:1]

    report = {name: summarize(runs, large) for name, runs in samples.items()}
    baseline_peak = report["baseline_unbounded"]["peak_rss_kib"]
    report["peak_rss_delta_kib"] = {
        "candidate_full": report["candidate_unbounded"]["peak_rss_kib"] - baseline_peak,
        "candidate_limited": report["candidate_limited"]["peak_rss_kib"] - baseline_peak,
    }
    full = report["baseline_unbounded"]["output_bytes"]
    limited = report["candidate_limited"]["output_bytes"]
    report.update(jobs=JOBS, limit=LIMIT, samples=SAMPLES,
                  output_reduction_pct=round(100 * (full - limited) / full, 4),
                  passed=100 * limited < full)
    if large:
        # The diagnostics alone occupy 19.5 MiB. Allow for allocator and runner variation.
        json_saved = (report["baseline_unbounded"]["median_peak_rss_kib"] -
                      report["candidate_unbounded"]["median_peak_rss_kib"])
        text_saved = (report["baseline_text"]["median_peak_rss_kib"] -
                      report["candidate_text"]["median_peak_rss_kib"])
        report.update(message_bytes_per_job=MESSAGE_BYTES, full_median_peak_rss_saved_kib=json_saved,
                      text_median_peak_rss_saved_kib=text_saved, minimum_savings_kib=MIN_SAVINGS_KIB,
                      passed=report["passed"] and min(json_saved, text_saved) >= MIN_SAVINGS_KIB)
    return report


class BenchmarkParser(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally echoes unexpected arguments, including private paths.
        self.exit(2, "Expected history.py BASELINE CANDIDATE [--large]\n")


if __name__ == "__main__":
    parser = BenchmarkParser(prog="history.py", description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--large", action="store_true", help="check full-list memory with 4 KiB diagnostics")
    args = parser.parse_args()
    try:
        report = compare(str(args.baseline.resolve(strict=True)), str(args.candidate.resolve(strict=True)),
                         large=args.large)
        print(json.dumps(report, separators=(",", ":")))
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except HistoryError as error:
        raise SystemExit(str(error)) from None
    except Exception as error:
        # Filesystem and decoding errors can contain paths or captured data.
        raise SystemExit(f"History benchmark failed ({type(error).__name__})") from None
    raise SystemExit(0 if report["passed"] else 1)
