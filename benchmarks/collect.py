"""Compare v0.3.1 and candidate stdin receipt collection offline on Linux.

GNU time measures CLI peak RSS and minor page faults without Python's RSS
floor. Wall time includes the launcher and stdin transfer. Alternate binaries
for legacy receipts, then measure compact Claude receipts on the candidate
alone. Discard one warmup per case. Only correctness failures stop the comparison.

median_rchar_bytes measures logical bytes read and median_read_calls counts
read calls (Linux rchar and syscr). Both include GNU time, the CLI reading
stdin and Python reading the output pipes. These totals cannot isolate parser
reads or measure physical disk traffic. Missing counters report null.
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
    # Both versions accept the original per-stream digest format.
    data = dict(job=JOB, exit=0, **DROPPED)
    for name, stream in STREAMS.items():
        data[name] = b64encode(stream).decode("ascii")
        data[name + "_sha256"] = sha256(stream).hexdigest()
    return (json.dumps(data) + "\n").encode()


def compact_receipt():
    data = dict(job=JOB, exit=0,
                o=b64encode(STREAMS["stdout"]).decode("ascii"), od=DROPPED["stdout_dropped"],
                e=b64encode(STREAMS["stderr"]).decode("ascii"), ed=DROPPED["stderr_dropped"])
    fields = "\n".join(str(data[k]) for k in ("job", "exit", "o", "od", "e", "ed"))
    data["h"] = b64encode(sha256(fields.encode("ascii")).digest()).decode("ascii")
    return (json.dumps(data, separators=(",", ":")) + "\n").encode("ascii")


def sample(binary, payload, provider="codex-agent"):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        job = root / "jobs" / JOB
        job.parent.mkdir(mode=0o700)
        job.mkdir(mode=0o700)
        meta = job / "meta.json"
        initial = dict(id=JOB, provider=provider, mode="agent", state="unknown", exit=None, tail=4)
        meta.write_text(json.dumps(initial))
        env = dict(HOME=tmp, PATH=tmp, STRATO_STATE=tmp)
        metrics = root / "metrics"
        args = ["/usr/bin/time", "-f", "%M %R", "-o", metrics, binary, "collect", JOB, "-", "--json"]
        before = read_counters()
        start = time.perf_counter()
        result = subprocess.run(args, input=payload, env=env, capture_output=True, timeout=10)
        elapsed = (time.perf_counter() - start) * 1000
        # Reaping GNU time adds its reads and the CLI's to the harness totals.
        # Take the second snapshot before reading any saved files or metrics.
        after = read_counters()
        read_bytes = read_calls = None
        if before is not None and after is not None:
            read_bytes = after[0] - before[0] - before[2]
            read_calls = after[1] - before[1] - 1
        if result.returncode:
            raise ValueError("collection exited unsuccessfully")
        record = json.loads(result.stdout)
        saved = json.loads(meta.read_text())
        legacy = job / "receipt.json"
        counts = json.loads(legacy.read_text()) if legacy.exists() else {k: saved[k] for k in DROPPED}
        expected = dict(initial, state="done", exit=0, manual=True, **DROPPED)
        if result.stderr or saved != record or counts != DROPPED:
            raise ValueError("incorrect collection metadata or unexpected stderr")
        # Python equality alone accepts false and 0.0 as a zero byte count.
        for row, required in ((record, expected), (saved, expected), (counts, DROPPED)):
            if any(type(row[k]) is not type(v) or row[k] != v for k, v in required.items()):
                raise ValueError("incorrect collection field type or value")
        for name, stream in STREAMS.items():
            if (job / name).read_bytes() != stream:
                raise ValueError(f"incorrect collected {name}")
        rss, faults = map(int, metrics.read_text().split())
        return elapsed, rss, faults, read_bytes, read_calls


def summarize(name, rows):
    wall, rss, faults, read_bytes, read_calls = zip(*rows)
    return dict(binary=name, median_wall_ms=round(median(wall), 3),
                peak_rss_kib=max(rss), median_peak_rss_kib=median(rss),
                median_minor_faults=median(faults),
                median_rchar_bytes=median(read_bytes) if None not in read_bytes else None,
                median_read_calls=median(read_calls) if None not in read_calls else None)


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
        report[name] = summarize(name, rows)

    compact = compact_receipt()
    sample(candidate, compact, "claude")  # Warmup.
    rows = [sample(candidate, compact, "claude") for _ in range(SAMPLES)]
    report["candidate_claude_compact"] = dict(provider="claude", receipt_bytes=len(compact),
                                              **summarize("candidate", rows))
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
