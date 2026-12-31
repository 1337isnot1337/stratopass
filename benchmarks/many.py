"""Run python3 -I benchmarks/many.py PRIOR CANDIDATE on a Linux runner.

The prior CLI persists 128 offline local jobs once. For each verb compare
128 separate --brief calls with one grouped query over the same finished jobs.
Wall time includes Python launching and capturing the CLIs. Child CPU excludes
Python. Setup, warmup and validation are untimed. Both methods emit identical bytes. No job data is printed.
"""
import json
from pathlib import Path
import resource
from statistics import median
import subprocess
import sys
import tempfile
import time


CODES = (0, 7, 0, 125, 0, 23, 0, 0) * 16
SAMPLES = 3


def seed(prior, root, options):
    # Real program exits, including 125. Neither saved stream belongs in --brief.
    command = ["--provider", "local", "--", "/bin/sh", "-c",
               'printf out; printf err >&2; exit "$1"', "sh"]
    manifest = root / "batch.json"
    manifest.write_text(json.dumps([command + [str(n)] for n in CODES]), encoding="ascii")
    result = subprocess.run([prior, "batch", manifest, "--jobs", "1", "--json"], timeout=30, **options)
    rows = json.loads(result.stdout)
    if result.stderr or result.returncode != 7 or [r["exit"] for r in rows] != list(CODES):
        raise SystemExit("unexpected local batch outcomes")
    saved = {d.name: json.loads((d / "meta.json").read_bytes()) for d in (root / "state/jobs").iterdir()}
    if len(saved) != len(CODES) or saved != {r["id"]: r for r in rows}:
        raise SystemExit("missing or inconsistent persisted jobs")
    # Query in reverse. The first failure is now 23, distinct from the final
    # failure, the highest exit, and the batch's original first failure.
    return [r["id"] for r in reversed(rows)]


def child_cpu():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def measure(requests, options):
    before = child_cpu()
    start = time.perf_counter()
    results = [subprocess.run(args, timeout=5, **options) for args, _, _ in requests]
    wall = time.perf_counter() - start
    cpu = child_cpu() - before
    for result, (args, code, output) in zip(results, requests):
        if result.returncode != code or result.stdout != output or result.stderr:
            mode = "grouped" if len(args) > 4 else "separate"
            raise SystemExit(f"unexpected {mode} {args[1]} output or exit")
    return wall * 1000, cpu * 1000


def compare(action, prior, candidate, ids, options):
    separate = []
    grouped = bytearray()
    first_error = 0
    for job, code in zip(ids, reversed(CODES)):
        line = f"failed\t{code}\n".encode("ascii") if code else b"done\t0\n"
        status = code if action == "wait" else 0
        separate.append(([prior, action, job, "--brief"], status, line))
        grouped.extend(line)
        first_error = first_error or status
    many = [([candidate, action, *ids, "--brief"], first_error, bytes(grouped))]
    cases = {"prior_separate": separate, "candidate_many": many}
    samples = {name: [] for name in cases}
    for calls in cases.values():
        measure(calls[:1], options)
    for trial in range(SAMPLES):
        for name in (reversed(cases) if trial % 2 else cases):
            samples[name].append(measure(cases[name], options))
    report = dict(jobs=len(ids), aggregate_exit=first_error, samples=SAMPLES)
    for name, calls in cases.items():
        wall, cpu = zip(*samples[name])
        report[name] = dict(invocations=len(calls), stdout_bytes=sum(len(line) for _, _, line in calls),
                            median_wall_ms=round(median(wall), 3), median_child_cpu_ms=round(median(cpu), 3))
    return report


def main():
    if len(sys.argv) != 3:
        raise SystemExit("usage: many.py PRIOR CANDIDATE")
    prior, candidate = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
    if prior.samefile(candidate):
        raise SystemExit("expected distinct prior and candidate executables")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        env = dict(HOME=tmp, PATH=tmp, TMPDIR=tmp, STRATO_STATE=str(root / "state"))
        options = dict(env=env, cwd=root, stdin=subprocess.DEVNULL, capture_output=True)
        ids = seed(prior, root, options)
        print(json.dumps({verb: compare(verb, prior, candidate, ids, options)
                          for verb in ("status", "wait")}))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("many benchmark failed during setup or response verification") from None
