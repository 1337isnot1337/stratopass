"""Measure disk usage for completed jobs on Linux, including their directories."""
import argparse
from base64 import b64encode
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
import subprocess
import tempfile
import time


JOBS = 64
SAMPLES = 3


def sample(binary, reader, legacy):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        env = dict(HOME=tmp, PATH=tmp, STRATO_STATE=tmp)
        jobs = root / "jobs"
        jobs.mkdir(mode=0o700)
        expected = {}
        elapsed = 0
        for index in range(JOBS):
            key = f"{index:016x}"
            job = jobs / key
            job.mkdir(mode=0o700)
            meta = job / "meta.json"
            initial = dict(id=key, provider="codex-agent", mode="agent", state="unknown",
                           created_ms=1000 + index, exit=None, tail=64)
            meta.write_text(json.dumps(initial))
            code = 17 if index % 4 == 0 else 0
            out = bytes(range(64)) if code else b"done\n"
            err = b"failure\n" if code else b""
            packet = dict(job=key, exit=code, o=b64encode(out).decode(), od=index + 1 if code else 0,
                          e=b64encode(err).decode(), ed=0)
            values = "\n".join(map(str, packet.values())).encode()
            packet["h"] = b64encode(sha256(values).digest()).decode()
            payload = json.dumps(packet).encode()
            start = time.perf_counter()
            proc = subprocess.run([binary, "collect", key, "-", "--json"], env=env,
                                  input=payload, capture_output=True, timeout=10)
            elapsed += time.perf_counter() - start
            row = json.loads(meta.read_bytes())
            if proc.returncode != code or proc.stderr or json.loads(proc.stdout) != row:
                raise ValueError("unexpected collection result")
            target = dict(initial, manual=True, state="failed" if code else "done", exit=code,
                          stdout_dropped=packet["od"], stderr_dropped=0, finished_ms=row["finished_ms"])
            if not legacy and not packet["od"]:
                fields = "\n".join((key, str(code), sha256(out).hexdigest(), sha256(err).hexdigest()))
                target["logs_sha256"] = sha256(fields.encode("ascii")).hexdigest()
            if row != target or (job / "receipt.json").exists() != legacy:
                raise ValueError("wrong metadata or unexpected duplicate file")
            if (job / "stdout").read_bytes() != out or (job / "stderr").read_bytes() != err:
                raise ValueError("output changed")
            expected[key] = row

        # Check both directions across upgrades without running a provider.
        listing = subprocess.check_output([reader, "list", "--json"], env=env, timeout=10)
        if json.loads(listing) != list(reversed(expected.values())):
            raise ValueError("the other CLI could not read this history")
        entries = [p.stat() for p in jobs.rglob("*")]
        return dict(files=len(entries) - JOBS, allocated_bytes=sum(p.st_blocks * 512 for p in entries),
                    elapsed_ms=elapsed * 1000)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    args = parser.parse_args()
    pair = [args.before.resolve(), args.after.resolve()]
    data = [[], []]
    for i in range(SAMPLES + 1):
        for k in (i % 2, 1 - i % 2):
            row = sample(pair[k], pair[1 - k], k == 0)
            if i:
                data[k].append(row)
    if any(left["files"] - right["files"] != JOBS for left, right in zip(*data)):
        raise ValueError("expected to save one file per job")
    result = dict(jobs=JOBS, samples=SAMPLES, cross_read=True)
    for label, rows in zip(("before", "after"), data):
        result[label] = {name: round(median(row[name] for row in rows), 3) for name in rows[0]}
    print(json.dumps(result))


if __name__ == "__main__":
    main()
