"""Run python3 -I benchmarks/many.py PRIOR CANDIDATE on a Linux runner.

With --batch, compare JSON and compact output for 64 local commands and
64 commands using an offline SSH stand-in (32 each for ssh and codex).
Otherwise the prior CLI persists 128 offline local jobs once. For each verb compare
128 separate --brief calls with one grouped query over the same finished jobs.
Wall time includes launching and capturing the CLIs. Child CPU excludes this
Python process. The optional Linux counters cover logical writes by this
process and its waited children, including output pipes. No job data is printed.
Setup and validation are untimed.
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


def writes():
    try:
        values = dict(line.split(": ") for line in Path("/proc/self/io").read_text().splitlines())
        return int(values["wchar"]), int(values["syscw"])
    except (OSError, KeyError, ValueError):
        return None


def run_batch(binary, root, options, *, mixed=False, compact=False):
    # Real program exits, including 125. Neither saved stream belongs in --brief.
    local = ["--provider", "local"]
    targets = [local]
    if mixed:
        # PATH contains only this private stand-in. Run the generated command locally.
        ssh = root / "ssh"
        ssh.write_text("""#!/bin/sh
set -eu
while [ "$#" -gt 0 ] && [ "$1" != -- ]; do shift; done
[ "$#" -eq 3 ] && [ "$2" = test.invalid ] || exit 90
export PATH=/usr/bin:/bin
exec /bin/sh -c "$3"
""")
        ssh.chmod(0o700)
        targets = [local, ["--provider", "ssh", "-w", "test.invalid"],
                   local, ["--provider", "codex", "-w", "test.invalid"]]
    command = ["--", "/bin/sh", "-c", 'printf out; printf err >&2; exit "$1"', "sh"]
    manifest = root / "batch.json"
    jobs = [targets[i % len(targets)] + command + [str(n)] for i, n in enumerate(CODES)]
    manifest.write_text(json.dumps(jobs), encoding="ascii")
    flag = "--brief" if compact else "--json"
    before = writes()
    cpu, start = child_cpu(), time.perf_counter()
    result = subprocess.run([binary, "batch", manifest, "--jobs", "1", flag], timeout=30, **options)
    wall, cpu = time.perf_counter() - start, child_cpu() - cpu
    after = writes()
    counts = [b - a for a, b in zip(before, after)] if before and after else [None, None]
    folder = root / "state/jobs"
    saved = {d.name: json.loads((d / "meta.json").read_bytes()) for d in folder.iterdir()}
    if compact:
        rows = [saved[line[:16]] for line in result.stdout.decode("ascii").splitlines()]
        expected = "".join(f"{r['id']}\t{r['state']}\t{r['exit']}\n" for r in rows)
        assert result.stdout == expected.encode("ascii")
    else:
        rows = json.loads(result.stdout)
    if result.stderr or result.returncode != 7 or [r["exit"] for r in rows] != list(CODES):
        raise SystemExit("unexpected local batch outcomes")
    if len(saved) != len(CODES) or saved != {r["id"]: r for r in rows}:
        raise SystemExit("missing or inconsistent persisted jobs")
    if mixed:
        assert [row["provider"] for row in rows] == [args[1] for args in jobs]
        for name in saved:
            assert (folder / name / "stdout").read_bytes() == b"out"
            assert (folder / name / "stderr").read_bytes() == b"err"
    # Query in reverse. The first failure is now 23, distinct from the final
    # failure, the highest exit, and the batch's original first failure.
    return [r["id"] for r in reversed(rows)], (len(result.stdout), wall * 1000, cpu * 1000, *counts)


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


def compare_batch(prior, candidate):
    report = dict(jobs=len(CODES), samples=SAMPLES, first_failure=7,
                  providers={"local": 64, "ssh": 32, "codex": 32})
    modes = [("metadata", prior), ("candidate", candidate), ("brief", candidate)]
    results = {name: [] for name, _ in modes}
    for i in range(SAMPLES):
        for name, binary in modes[i:] + modes[:i]:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                env = dict(HOME=tmp, PATH=tmp, TMPDIR=tmp, STRATO_STATE=str(root / "state"))
                options = dict(env=env, cwd=root, stdin=subprocess.DEVNULL, capture_output=True)
                _, sample = run_batch(binary, root, options, mixed=True, compact=name == "brief")
                results[name].append(sample)
    for name, samples in results.items():
        sizes, wall, cpu, logical, calls = zip(*samples)
        report[name] = dict(bytes=median(sizes), median_wall_ms=round(median(wall), 3),
                            median_child_cpu_ms=round(median(cpu), 3),
                            median_logical_write_bytes=median(logical) if all(logical) else None,
                            median_write_calls=median(calls) if all(calls) else None)
    assert report["metadata"]["bytes"] == report["candidate"]["bytes"]
    assert report["brief"]["bytes"] == 3216 and report["metadata"]["bytes"] > 3216
    return report


def main():
    batch = sys.argv[3:] == ["--batch"]
    if len(sys.argv) != (4 if batch else 3):
        raise SystemExit("usage: many.py PRIOR CANDIDATE [--batch]")
    prior, candidate = (Path(arg).resolve(strict=True) for arg in sys.argv[1:3])
    if prior.samefile(candidate):
        raise SystemExit("expected distinct prior and candidate executables")
    if batch:
        print(json.dumps(compare_batch(prior, candidate)))
        return
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        env = dict(HOME=tmp, PATH=tmp, TMPDIR=tmp, STRATO_STATE=str(root / "state"))
        options = dict(env=env, cwd=root, stdin=subprocess.DEVNULL, capture_output=True)
        ids, _ = run_batch(prior, root, options)
        print(json.dumps({verb: compare(verb, prior, candidate, ids, options)
                          for verb in ("status", "wait")}))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("many benchmark failed during setup or response verification") from None
