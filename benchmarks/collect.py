"""Compare v0.3.1 and candidate stdin receipt collection offline on Linux.

GNU time measures CLI peak RSS and minor page faults without Python's RSS
floor. Wall time includes the launcher and stdin transfer. Discard one warmup
per binary and alternate order. Only correctness failures stop the comparison.
Linux logical bytes (rchar) and read calls (syscr) cover the whole invocation,
including GNU time and the harness's pipe reads. Missing counters report null.
"""
import argparse
from base64 import b64encode
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
import subprocess
import tempfile
import time


SAMPLES = 3
JOB = "0123456789abcdef"
STREAMS = {"stdout": b"\x00ok\xff", "stderr": b"E\x00\n"}
DROPPED = {"stdout_dropped": 3, "stderr_dropped": 0}


def read_counters():
    try:
        # One unbuffered read lets us subtract the snapshot's own cost.
        with open("/proc/self/io", "rb", buffering=0) as stats:
            data = stats.read(4096)
        fields = dict(line.split(b": ") for line in data.splitlines())
        return int(fields[b"rchar"]), int(fields[b"syscr"]), len(data)
    except (OSError, KeyError, ValueError):
        return None


def receipt():
    data = dict(job=JOB, exit=0, **DROPPED)
    for name, stream in STREAMS.items():
        data[name] = b64encode(stream).decode("ascii")
        data[name + "_sha256"] = sha256(stream).hexdigest()
    return (json.dumps(data) + "\n").encode()


def sample(binary, payload):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        job = root / "jobs" / JOB
        job.parent.mkdir(mode=0o700)
        job.mkdir(mode=0o700)
        meta = job / "meta.json"
        initial = dict(id=JOB, provider="codex-agent", mode="agent", state="unknown", exit=None, tail=4)
        meta.write_text(json.dumps(initial))
        env = dict(HOME=tmp, PATH=tmp, STRATO_STATE=tmp)
        metrics = root / "metrics"
        args = ["/usr/bin/time", "-f", "%M %R", "-o", metrics, binary, "collect", JOB, "-", "--json"]
        before = read_counters()
        start = time.perf_counter()
        result = subprocess.run(args, input=payload, env=env, capture_output=True, timeout=10)
        elapsed = (time.perf_counter() - start) * 1000
        # Linux adds child I/O to the parent's counters on reap.
        after = read_counters()
        read_bytes = read_calls = None
        if before is not None and after is not None:
            read_bytes = after[0] - before[0] - before[2]
            read_calls = after[1] - before[1] - 1
        if result.returncode:
            raise ValueError("collection exited unsuccessfully")
        record = json.loads(result.stdout)
        expected = dict(initial, state="done", exit=0, manual=True, **DROPPED)
        if (result.stderr or json.loads(meta.read_text()) != record or
                any(record[k] != v or type(record[k]) != type(v) for k, v in expected.items()) or
                json.loads((job / "receipt.json").read_text()) != DROPPED):
            raise ValueError("incorrect collection metadata or unexpected stderr")
        for name, stream in STREAMS.items():
            if (job / name).read_bytes() != stream:
                raise ValueError(f"incorrect collected {name}")
        rss, faults = map(int, metrics.read_text().split())
        return elapsed, rss, faults, read_bytes, read_calls


def compare(baseline, candidate):
    payload = receipt()
    paths = {"baseline": baseline, "candidate": candidate}
    runs = {name: [] for name in paths}
    for trial in range(SAMPLES + 1):
        for name in (reversed(paths) if trial % 2 else paths):
            result = sample(paths[name], payload)
            if trial:
                runs[name].append(result)
    report = dict(samples=SAMPLES, receipt_bytes=len(payload))
    for name, rows in runs.items():
        wall, rss, faults, read_bytes, read_calls = zip(*rows)
        report[name] = dict(binary=name, median_wall_ms=round(median(wall), 3),
                            peak_rss_kib=max(rss), median_peak_rss_kib=median(rss),
                            median_minor_faults=median(faults),
                            median_rchar_bytes=median(read_bytes) if None not in read_bytes else None,
                            median_read_calls=median(read_calls) if None not in read_calls else None)
    return report


class BenchmarkParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Expected collect.py BASELINE CANDIDATE\n")


def main():
    parser = BenchmarkParser(prog="collect.py", description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    report = compare(args.baseline.resolve(strict=True), args.candidate.resolve(strict=True))
    print(json.dumps(report, separators=(",", ":")))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except subprocess.TimeoutExpired:
        raise SystemExit("collection benchmark timed out") from None
    except Exception:
        # OS and subprocess errors can include paths, job IDs and child output.
        raise SystemExit("collection benchmark failed") from None
