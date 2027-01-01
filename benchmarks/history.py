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
listing format with 4 KiB diagnostics on every job. Use --remote with
v0.3.18 to compare both formats on small jobs with account and timing fields.
The --remote fixture is offline and requires a 2 MiB drop in each format.
Use --filter with v0.3.21 for ten unconfirmed jobs on one of ten accounts.
Add --provider instead with v0.3.28 for ten unconfirmed Codex agent jobs
across four accounts. Both baselines have the exact cutoff in advance.
External filtering is untimed. Use --accounts with v0.3.29 or v0.3.30
to compare per-account stats with one grouped query over the same jobs.
Use --timings with v0.3.32 for per-account percentiles versus listing the underlying jobs.
"""

import argparse
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import tempfile
import time


JOBS = 5000
LIMIT = 10
SAMPLES = 3
MESSAGE_BYTES = 4096
MIN_SAVINGS_KIB = 8192


class HistoryError(Exception):
    """Benchmark checks whose messages are safe to display."""


def seed(root, large=False, remote=False, filtered=False, by_provider=False, timings=False, truncated=False):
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
        if remote:
            row.update(provider="gemini", account="build", script=True, timeout=390,
                       wait_slot=30, slot_wait_ms=i % 2, tail=44500,
                       stdout_dropped=0, stderr_dropped=0,
                       remote_id="1638d27f-21fe-49b3-89ce-ec8fa85aed61")
        if filtered:
            row["account"] = f"build-{i % 10}"
            if by_provider and i % 10 == 0:
                row.update(provider="codex-agent", mode="agent", account=f"cloud-{(i // 10) % 4}")
            if i % 41 == 0:
                row.update(state="unknown", exit=None)
                del row["stdout_dropped"], row["stderr_dropped"]
        if truncated:
            if i % 125 == 0:
                row["stderr_dropped" if i % 250 else "stdout_dropped"] = i + 1
            if i % 100 == 0:
                row.update(state="failed", exit=23)
        if timings:
            # Most jobs start promptly. A few wait two minutes for a slot.
            wait = 120000 if i % 11 == 0 else 0
            start = created + wait + i % 211
            row.update(wait_slot=300, slot_wait_ms=wait, started_ms=start, finished_ms=start + i * 83 % 53000)
            if i % 41 == 0:
                del row["finished_ms"]
        (directory / "meta.json").write_text(json.dumps(row), encoding="utf-8")
        records.append(row)
    return sorted(records, key=lambda row: row["created_ms"], reverse=True)


def listing(rows):
    # The fixture uses ASCII strings, integers and booleans.
    return json.dumps(rows, sort_keys=True, separators=(",", ":")).encode("ascii") + b"\n"


def text_listing(rows):
    return "".join("\t".join(str(row[key]) for key in ("id", "provider", "state", "exit", "remote_id")
                            if key in row) + "\n" for row in rows).encode("ascii")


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
            raise HistoryError(f"{args[1]} failed or wrote stderr (exit {os.waitstatus_to_exitcode(status)})")
        out.seek(0)
        output = out.read()
        if output != expected:
            format_name = "JSON" if "--json" in args else "text"
            raise HistoryError(f"{args[1]} output differs from the expected {format_name}")
        return wall_ms, (usage.ru_utime + usage.ru_stime) * 1000, int(metrics.read_text()), len(output), reads


def summarize(samples, include_median_peak=False):
    wall, cpu, rss, sizes, reads = zip(*samples)
    if len(set(sizes)) != 1:
        raise HistoryError("output size varied across identical requests")
    result = dict(median_wall_ms=round(median(wall), 3),
                  median_cli_and_launcher_cpu_ms=round(median(cpu), 3),
                  peak_rss_kib=max(rss), output_bytes=sizes[0],
                  median_cli_and_launcher_rchar_bytes=median(reads) if None not in reads else None)
    if include_median_peak:
        result["median_peak_rss_kib"] = median(rss)
    return result


def compare_accounts(baseline, candidate):
    # Give the older CLI all the aliases up front. Its per-account scans
    # also produce the reference measurements for checking the grouped output.
    with tempfile.TemporaryDirectory() as tmp:
        env = {"HOME": tmp, "STRATO_STATE": tmp, "PATH": os.defpath}
        rows = seed(Path(tmp), remote=True, filtered=True, by_provider=True)
        names = sorted({row["account"] for row in rows})
        reference = {}
        separate = []
        for name in names:
            cmd = [baseline, "stats", "--account", name, "--json"]
            data = subprocess.check_output(cmd, env=env, stdin=subprocess.DEVNULL, stderr=subprocess.PIPE)
            separate.append((cmd, data))
            reference[name] = json.loads(data)["overall"]
        if len(names) != 13 or sum(row["jobs"] for row in reference.values()) != JOBS:
            raise HistoryError("unexpected account fixture")
        total = subprocess.check_output([baseline, "stats", "--json"], env=env,
                                        stdin=subprocess.DEVNULL, stderr=subprocess.PIPE)
        expected = listing(dict(accounts=reference, overall=json.loads(total)["overall"]))
        grouped = [([candidate, "stats", "--by-account", "--json"], expected)]
        cases = [("separate", separate), ("grouped", grouped)]
        samples = {key: [] for key, _ in cases}
        for trial in range(SAMPLES + 1):
            for key, requests in cases if trial % 2 == 0 else reversed(cases):
                results = [measure(cmd, env, expected) for cmd, expected in requests]
                wall, cpu, rss, output, reads = zip(*results)
                if trial:
                    samples[key].append((sum(wall), sum(cpu), max(rss), sum(output),
                                         sum(reads) if None not in reads else None))
    report = {name: summarize(trials, True) for name, trials in samples.items()}
    before, after = report["separate"], report["grouped"]
    cpu = "median_cli_and_launcher_cpu_ms"
    reads = "median_cli_and_launcher_rchar_bytes"
    passed = before[cpu] > 5 * after[cpu] > 0
    if before[reads] is not None and after[reads] is not None:
        passed = passed and before[reads] > 8 * after[reads] > 0
    report.update(jobs=JOBS, accounts=len(names), samples=SAMPLES, passed=passed)
    return report


def measure_cases(cases, env):
    samples = {name: [] for name, _, _ in cases}
    for trial in range(SAMPLES + 1):
        first = trial % len(cases)
        for name, args, expected in cases[first:] + cases[:first]:
            result = measure(args, env, expected)
            if trial:
                samples[name].append(result)
    return {name: summarize(runs, True) for name, runs in samples.items()}


def compare_truncated(baseline, candidate):
    def compact(rows):
        lines = []
        for row in rows:
            line = [row["id"], row["state"], row["exit"]]
            drops = [row["stdout_dropped"], row["stderr_dropped"]]
            if any(drops):
                line.extend(drops)
            lines.append("\t".join(map(str, line)) + "\n")
        return "".join(lines).encode("ascii")

    with tempfile.TemporaryDirectory() as tmp:
        env = {"HOME": tmp, "STRATO_STATE": tmp, "PATH": os.defpath}
        history = seed(Path(tmp), remote=True, truncated=True)
        successful = [r for r in history if r["state"] == "done"]
        matches = [r for r in successful if r["stdout_dropped"] or r["stderr_dropped"]]
        flags = ["list", "--state", "done", "--brief"]
        report = measure_cases([
            ("listing", [baseline, *flags], compact(successful)),
            ("truncated", [candidate, *flags, "--truncated"], compact(matches)),
        ], env)
    report.update(jobs=JOBS, successful=len(successful), matches=len(matches), samples=SAMPLES,
                  passed=0 < report["truncated"]["output_bytes"] * 50 < report["listing"]["output_bytes"])
    return report


def compare_timings(baseline, candidate):
    # The previous CLI exposes these timestamps through list. Exclude the
    # consumer's work to parse that listing and calculate the percentiles.
    def ranks(values):
        ordered = sorted(values)
        n = len(ordered)
        return dict(known=n, p50=ordered[(n + 1) // 2 - 1], p95=ordered[(95 * n + 99) // 100 - 1])

    def summary(rows):
        return dict(jobs=len(rows),
                    start_delay_ms=ranks(r["started_ms"] - r["created_ms"] for r in rows),
                    wall_ms=ranks(r["finished_ms"] - r["started_ms"] for r in rows if "finished_ms" in r),
                    slot_wait_ms=ranks(r["slot_wait_ms"] for r in rows))

    with tempfile.TemporaryDirectory() as tmp:
        env = {"HOME": tmp, "STRATO_STATE": tmp, "PATH": os.defpath}
        history = seed(Path(tmp), remote=True, filtered=True, by_provider=True, timings=True)
        grouped = {}
        for row in history:
            grouped.setdefault(row["account"], []).append(row)
        expected = dict(overall=summary(history), accounts={k: summary(v) for k, v in grouped.items()})
        report = measure_cases([
            ("listing", [baseline, "list", "--json"], listing(history)),
            ("timings", [candidate, "stats", "--by-account", "--timings", "--json"], listing(expected)),
        ], env)
    report.update(jobs=JOBS, accounts=len(grouped), samples=SAMPLES,
                  passed=report["timings"]["output_bytes"] * 100 < report["listing"]["output_bytes"])
    return report


def compare_filter(baseline, candidate, by_provider=False):
    # In the baseline even an agent that knows the exact cutoff has to
    # request every newer record to find the oldest of the ten matches.
    with tempfile.TemporaryDirectory() as tmp:
        env = {"HOME": tmp, "STRATO_STATE": tmp, "PATH": os.defpath}
        history = seed(Path(tmp), remote=True, filtered=True, by_provider=by_provider)
        prior = [baseline, "list"]
        if by_provider:
            # This release can narrow the search to unconfirmed jobs first.
            prior.extend(["--state", "unknown"])
            history = [r for r in history if r["state"] == "unknown"]
            matches = [r for r in history if r["provider"] == "codex-agent"]
            selector = ["--provider", "codex-agent"]
        else:
            matches = [r for r in history if r["account"] == "build-3" and r["state"] == "unknown"]
            selector = ["--account", "build-3"]
        selected = matches[:LIMIT]
        cutoff = history.index(selected[-1]) + 1
        assert len(matches) > LIMIT and cutoff > LIMIT
        if by_provider:
            assert len({r["account"] for r in selected}) == 4
        flags = ["list", "--state", "unknown", *selector, "--limit", str(LIMIT)]
        compact = "".join(row["id"] + "\tunknown\t-\n" for row in selected).encode("ascii")
        cases = [
            ("baseline", [*prior, "--limit", str(cutoff), "--json"], listing(history[:cutoff])),
            ("filtered", [candidate, *flags, "--json"], listing(selected)),
            ("brief", [candidate, *flags, "--brief"], compact),
        ]
        report = measure_cases(cases, env)
    factor = 5 if by_provider else 100
    passed = (report["brief"]["output_bytes"] < report["filtered"]["output_bytes"] and
              report["filtered"]["output_bytes"] * factor < report["baseline"]["output_bytes"])
    report.update(jobs=JOBS, accounts=13 if by_provider else 10, matches=len(matches), cutoff=cutoff, limit=LIMIT,
                  samples=SAMPLES, passed=passed)
    return report


def compare(baseline, candidate, large=False, remote=False, filtered=False, by_provider=False):
    if filtered or by_provider:
        return compare_filter(baseline, candidate, by_provider)
    with tempfile.TemporaryDirectory() as tmp:
        env = {"HOME": tmp, "STRATO_STATE": tmp, "PATH": os.defpath}
        history = seed(Path(tmp), large, remote)
        full_json = listing(history)
        cases = [
            ("baseline_unbounded", [baseline, "list", "--json"], full_json),
            ("candidate_unbounded", [candidate, "list", "--json"], full_json),
            ("candidate_limited", [candidate, "list", "--limit", str(LIMIT), "--json"], listing(history[:LIMIT])),
        ]
        if large or remote:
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

    report = {name: summarize(runs, large or remote) for name, runs in samples.items()}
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
    if large or remote:
        # The large case includes 19.5 MiB of diagnostics. The smaller remote
        # records mainly exercise the cost of keeping parsed fields alive.
        json_saved = (report["baseline_unbounded"]["median_peak_rss_kib"] -
                      report["candidate_unbounded"]["median_peak_rss_kib"])
        text_saved = (report["baseline_text"]["median_peak_rss_kib"] -
                      report["candidate_text"]["median_peak_rss_kib"])
        minimum = MIN_SAVINGS_KIB if large else 2048
        report.update(message_bytes_per_job=MESSAGE_BYTES if large else 0,
                      full_median_peak_rss_saved_kib=json_saved,
                      text_median_peak_rss_saved_kib=text_saved, minimum_savings_kib=minimum,
                      passed=report["passed"] and min(json_saved, text_saved) >= minimum)
    return report


class BenchmarkParser(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally echoes unexpected arguments, including private paths.
        self.exit(2, "Expected history.py BASELINE CANDIDATE [--large | --remote | --filter | --provider | --accounts | --timings]\n")


if __name__ == "__main__":
    parser = BenchmarkParser(prog="history.py", description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--large", action="store_true", help="check full-list memory with 4 KiB diagnostics")
    modes.add_argument("--remote", action="store_true", help="use offline records with account and timing fields")
    modes.add_argument("--filter", action="store_true", help="find recent jobs by account and state")
    modes.add_argument("--provider", action="store_true", help="find jobs from one provider across accounts")
    modes.add_argument("--accounts", action="store_true", help="compare separate and grouped account stats")
    modes.add_argument("--timings", action="store_true", help="compare timing percentiles with a full listing")
    modes.add_argument("--truncated", action="store_true", help="find successful jobs with dropped output")
    args = parser.parse_args()
    try:
        paths = [str(path.resolve(strict=True)) for path in (args.baseline, args.candidate)]
        if args.truncated:
            report = compare_truncated(*paths)
        elif args.timings:
            report = compare_timings(*paths)
        elif args.accounts:
            report = compare_accounts(*paths)
        else:
            report = compare(*paths, large=args.large, remote=args.remote,
                             filtered=args.filter, by_provider=args.provider)
        print(json.dumps(report, separators=(",", ":")))
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except HistoryError as error:
        raise SystemExit(str(error)) from None
    except Exception as error:
        # Filesystem and decoding errors can contain paths or captured data.
        raise SystemExit(f"History benchmark failed ({type(error).__name__})") from None
    raise SystemExit(0 if report["passed"] else 1)
