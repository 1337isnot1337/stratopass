"""Compare v0.3.1 and candidate stdin receipt collection offline on Linux.

GNU time measures CLI peak RSS and minor page faults without Python's RSS
floor. Wall time includes the launcher and stdin transfer. Discard one warmup
per binary and alternate order. Only correctness failures stop the comparison.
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
        start = time.perf_counter()
        result = subprocess.run(args, input=payload, env=env, capture_output=True, timeout=10, check=True)
        elapsed = (time.perf_counter() - start) * 1000
        record = json.loads(result.stdout)
        expected = dict(initial, state="done", exit=0, manual=True, **DROPPED)
        if (result.stderr or json.loads(meta.read_text()) != record or
                any(record[k] != v or type(record[k]) != type(v) for k, v in expected.items()) or
                json.loads((job / "receipt.json").read_text()) != DROPPED):
            raise ValueError(f"{binary} incorrect collection metadata or unexpected stderr")
        for name, stream in STREAMS.items():
            if (job / name).read_bytes() != stream:
                raise ValueError(f"{binary} incorrect collected {name}")
        rss, faults = map(int, metrics.read_text().split())
        return elapsed, rss, faults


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
        wall, rss, faults = zip(*rows)
        report[name] = dict(binary=str(paths[name]), median_wall_ms=round(median(wall), 3),
                            peak_rss_kib=max(rss), median_peak_rss_kib=median(rss),
                            median_minor_faults=median(faults))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    report = compare(args.baseline.resolve(strict=True), args.candidate.resolve(strict=True))
    print(json.dumps(report, separators=(",", ":")))
