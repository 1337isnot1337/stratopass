"""Time a two-account batch on Linux with offline SSH stand-ins.

Both runs use eight 120 ms jobs, two workers, and a ten-second slot wait.
Compare v0.3.17 with a build that supports --one-per-account. The manifest
groups each account's four jobs together to expose waiting behind a peer.
"""
import json
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
import time


STUB = r"""
import sys, time
start = time.monotonic_ns()
label = sys.argv[-1].split("'")[-2]
assert len(label) == 2 and label[0] in "ab" and label[1] in "0123"
assert sys.argv[-2] == label[0] + ".invalid"
time.sleep(.12)
with open(label, "x") as log:
    print(start, time.monotonic_ns(), file=log)
"""
ROWS = [alias + str(index) for alias in ("a", "b") for index in range(4)]


def replay(binary, separate):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        env = dict(HOME=tmp, PATH=tmp, STRATO_STATE=str(root / "state"),
                   STRATO_ACCOUNTS=str(root / "accounts.json"))

        def call(*args):
            result = subprocess.run([binary, *args], cwd=root, env=env, stdin=subprocess.DEVNULL,
                                    capture_output=True, timeout=20)
            if result.returncode or result.stderr:
                raise ValueError(f"{args[0]} failed with exit {result.returncode}: {result.stderr[:120]}")
            return result.stdout

        ssh = root / "ssh"
        ssh.write_text(f"#!{sys.executable} -IS\n" + STUB)
        ssh.chmod(0o700)
        for account in ("a", "b"):
            call("accounts", "add", account, "--provider", "ssh", "-w", account + ".invalid",
                 "--bin", ssh)
        manifest = root / "jobs.json"
        manifest.write_text(json.dumps([
            ["--account", label[0], "--wait-slot", "10", "--", label] for label in ROWS
        ]))
        flags = ["--one-per-account"] if separate else []
        start = time.monotonic_ns()
        raw = call("batch", manifest, "--jobs", "2", "--json", *flags)
        elapsed = (time.monotonic_ns() - start) / 1e6
        jobs = json.loads(raw)
        assert [job["account"] for job in jobs] == [label[0] for label in ROWS]
        assert all(job["state"] == "done" and job["exit"] == 0 for job in jobs)
        intervals = {name: tuple(map(int, (root / name).read_text().split())) for name in ROWS}
        for account in ("a", "b"):
            order = sorted((n for n in ROWS if n[0] == account), key=intervals.get)
            assert all(intervals[left][1] <= intervals[right][0]
                       for left, right in zip(order, order[1:]))
            if separate:
                assert order == sorted(order)
        overlap = sum(max(0, min(a[1], b[1]) - max(a[0], b[0]))
                      for a in (intervals[n] for n in ROWS[:4])
                      for b in (intervals[n] for n in ROWS[4:]))
        return elapsed, overlap / 1e6, sum(job["slot_wait_ms"] for job in jobs)


def measure(first, second):
    results = {"v0317": [], "candidate": []}
    for trial in range(3):
        pair = [("v0317", first), ("candidate", second)]
        for name, binary in reversed(pair) if trial % 2 else pair:
            results[name].append(replay(binary, name == "candidate"))
    fields = ("median_wall_ms", "median_overlap_ms", "median_sum_slot_wait_ms")
    return {name: {key: round(median(values), 3) for key, values in zip(fields, zip(*samples))}
            for name, samples in results.items()}


if __name__ == "__main__":
    old, new = [Path(arg).resolve(strict=True) for arg in sys.argv[1:]]
    print(json.dumps(measure(old, new), separators=(",", ":")))
