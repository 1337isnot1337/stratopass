"""Measure the local cost of requiring all output from a single program."""
import json
from pathlib import Path
import resource
from statistics import median
import subprocess
import sys
import tempfile
import time


def child_cpu():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def sample(cli, combined, data):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "report").write_bytes(data)
        state = root / "state"
        calls = 0

        def run(*args):
            nonlocal calls
            calls += 1
            p = subprocess.run([cli, *args], env=dict(HOME=tmp, STRATO_STATE=str(state)),
                               cwd=root, capture_output=True, stdin=subprocess.DEVNULL,
                               check=True, timeout=10)
            assert not p.stderr
            return p.stdout

        start_cpu, start = child_cpu(), time.perf_counter()
        output = run("run", "--provider", "local", "--require-complete" if combined else "--brief",
                     "--", "/bin/cat", "report")
        if not combined:
            job, outcome, code = output.decode().strip().split("\t")
            assert outcome == "done" and code == "0"
            output = run("result", job, "--require-complete")
        elapsed = time.perf_counter() - start
        cpu = child_cpu() - start_cpu
        assert output == data
        [record] = (state / "jobs").glob("*/meta.json")
        assert json.loads(record.read_bytes())["state"] == "done"
        return calls, elapsed * 1000, cpu * 1000


def compare(old, new):
    data = bytes(i % 256 for i in range(15076))
    report = dict(samples=11, stdout_bytes=len(data))
    cases = {"baseline": old, "candidate": new}
    results = {name: [] for name in cases}
    for i in range(report["samples"] + 1):
        for name in (cases if i % 2 == 0 else reversed(cases)):
            row = sample(cases[name], name == "candidate", data)
            assert row[0] == (1 if name == "candidate" else 2)
            if i:
                results[name].append(row)
    for name, rows in results.items():
        calls, wall, cpu = map(median, zip(*rows))
        report[name] = dict(cli_calls=calls, median_wall_ms=round(wall, 3), median_cpu_ms=round(cpu, 3))
    return report


if __name__ == "__main__":
    if len(sys.argv) != 3 or not __debug__:
        sys.exit("Run strict_run.py BASELINE CANDIDATE with assertions enabled")
    print(json.dumps(compare(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))))
