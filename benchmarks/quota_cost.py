"""Linux offline quota benchmark. Run python3 -I benchmarks/quota_cost.py V037 CANDIDATE.

Time a wave of independent accounts --brief processes sharing a registry.
Wall time covers first launch through last reply. Child CPU sums all clients
and adapters. Preparing inputs, one warmup per case and checks are untimed.
The shell adapter rereads a synthetic local monitor export on every call.
The detailed and compact exports describe identical capacity. The missing
adapter control includes the same pins and slot probes with all accounts
unavailable. The empty registry tests the candidate's adapter skip. Neither
control represents usable capacity. Pair wall-time differences by generation.
After timing both builds, check the candidate's --ready output against the
same compact fixture. No network or monitor latency is simulated.
"""
import fcntl
import json
import os
from pathlib import Path
import resource
import signal
from statistics import median
import subprocess
import sys
import tempfile
import time


MODES = ("missing", "empty", "detailed", "compact")
SAMPLES = 2 * len(MODES)
ADAPTER = """#!/bin/sh
set -eu
printf Q >> "$TRACE"
[ "$#" -eq 1 ] && [ "$1" = accounts ] || exit 91
exec /bin/cat "$HOME/reply"
"""
SSH = """#!/bin/sh
printf S >> "$TRACE"
exit 92
"""


def setup(root, count):
    rows = {f"node{i:03d}": dict(provider="ssh", workspace=f"host{i}", identity=f"{i+1:064x}")
            for i in range(count)}
    (root / "locks").mkdir(mode=0o700)
    for name, script in (("adapter", ADAPTER), ("ssh", SSH)):
        path = root / name
        path.write_text(script)
        path.chmod(0o700)
    for name in ("adapter", "missing", "empty"):
        command = root / ("missing" if name == "missing" else "adapter")
        config = dict(accounts={} if name == "empty" else rows,
                      quota_command=str(command), quota_lock_dir=str(root / "locks"))
        (root / f"{name}.json").write_text(json.dumps(config))
    return rows


def fixture(rows, generation, locked):
    # Rotate the quota states independently of the two aliases used for real
    # lock contention. Changing percentages exposes reuse even on ready rows.
    snapshot, expected = {}, []
    for i, (name, record) in enumerate(rows.items()):
        k = 0 if i < 2 else (i - 2 + generation) % 9
        status = ("ready", "busy", "stale", "depleted/reserved", "identity-changed",
                  "unavailable", "disabled", "ready", "ready")[k]
        five = 40 + generation
        weekly = 0 if k == 3 else 80 - generation
        if k != 5:
            snapshot[name] = dict(state="disabled" if k == 6 else "ready", busy=k == 1,
                                  age_s=901 if k == 2 else 900 if k == 7 else 12,
                                  identity="a" * 64 if k == 4 else record["identity"],
                                  remaining_pct=dict(weekly=weekly, five_hour=five))
        windows = "" if k in (4, 5) else f"\tfive_hour={five}%\tweekly={weekly}%"
        if name == locked:
            status = "busy"
        expected.append(f"{name}\tssh\t{status}{windows}\n".encode("ascii"))
    # Only the producer omits its unused metadata. Both encodings retain
    # every identity, freshness, busy and capacity field for this generation.
    compact = json.dumps(snapshot, separators=(",", ":")).encode("ascii")
    for row in snapshot.values():
        row["detail"] = dict(label="synthetic-private", reset_s=3600, history=[40, 50, 60])
    detailed = json.dumps(snapshot).encode("ascii")
    return {"compact": compact, "detailed": detailed, "missing": b"", "empty": compact}, expected


def child_cpu():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def expired(*_):
    raise TimeoutError


def wave(binary, root, callers, registry, expected, probe, option="--brief"):
    env = dict(HOME=str(root), PATH=str(root), TMPDIR=str(root), STRATO_STATE=str(root / "state"),
               STRATO_CONFIG=str(root / "profiles.json"), STRATO_ACCOUNTS=str(root / f"{registry}.json"))
    traces = [root / f"calls{i}" for i in range(callers)]
    for trace in traces:
        trace.write_bytes(b"")
    environments = [dict(env, TRACE=str(trace)) for trace in traces]
    children = []
    # Guard the whole wave. Per-child timed waits can add a millisecond of
    # backoff to a listing that itself takes only a few milliseconds.
    signal.alarm(12)
    before = child_cpu()
    start = time.perf_counter()
    try:
        # Parallel waves use only 11 rows, comfortably below one pipe buffer.
        for child_env in environments:
            children.append(subprocess.Popen([binary, "accounts", option], cwd=root, env=child_env,
                                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                              stderr=subprocess.PIPE))
        replies = [child.communicate() for child in children]
        wall = (time.perf_counter() - start) * 1000
        cpu = (child_cpu() - before) * 1000
    finally:
        signal.alarm(0)
        for child in children:
            if child.returncode is None:
                child.kill()
                child.communicate()
    matched = set()
    extra_busy = output = calls = 0
    for child, trace, (out, err) in zip(children, traces, replies):
        seen = trace.read_bytes()
        lines = out.splitlines(keepends=True)
        if (child.returncode or err or seen != (b"Q" if probe else b"")
                or len(lines) != len(expected) or (root / "state").exists()):
            raise ValueError("invalid inventory or adapter count")
        calls += len(seen)
        output += len(out)
        for index, (line, want) in enumerate(zip(lines, expected)):
            if line == want:
                matched.add(index)
                continue
            # Baseline listings can briefly hold each other's slots. Only a
            # ready-to-busy change is conservative. Count every such observation.
            if callers == 1 or line != want.replace(b"\tready\t", b"\tbusy\t"):
                raise ValueError("wrong capacity or slot state")
            extra_busy += 1
    # Pins are distinct. At least one reader must observe each free slot.
    if len(matched) != len(expected):
        raise ValueError("no reader observed a free alias")
    return wall, cpu, output, calls, extra_busy


def compare(builds, count, callers):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        rows = setup(root, count)
        unavailable = [f"{name}\tssh\tunavailable\n".encode("ascii") for name in rows]
        results = {(name, mode): [] for name in builds for mode in MODES}
        results["candidate", "ready"] = []
        for generation in range(SAMPLES + 1):
            locked = f"node{generation % 2:03d}"
            payloads, expected = fixture(rows, generation, locked)
            with (root / "locks" / (locked + ".lock")).open("ab") as slot:
                fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
                # Each mode starts twice after warmup, once with each build first.
                offset = (generation // 2) % len(MODES)
                for mode in MODES[offset:] + MODES[:offset]:
                    reply = payloads[mode]
                    (root / "reply").write_bytes(reply)
                    registry = mode if mode in ("missing", "empty") else "adapter"
                    want = {"missing": unavailable, "empty": []}.get(mode, expected)
                    for name in reversed(builds) if generation % 2 else builds:
                        probe = registry == "adapter" or (mode == "empty" and name == "v037")
                        sample = wave(builds[name], root, callers, registry, want, probe)
                        if name == "candidate" and sample[-1]:
                            raise ValueError("concurrent inventory changed a free slot")
                        if generation:
                            results[name, mode].append((*sample, len(reply) if probe else 0))
                    if mode == "compact":
                        selected = [line for line in expected if line.split(b"\t")[2] == b"ready"]
                        sample = wave(builds["candidate"], root, callers, registry, selected, True, "--ready")
                        if generation:
                            results["candidate", "ready"].append((*sample, len(reply)))
        # A broken snapshot following valid data must never resurrect a ready alias.
        (root / "reply").write_bytes(b"{")
        for binary in builds.values():
            wave(binary, root, 1, "adapter", unavailable, True)

    report = dict(accounts=count, callers=callers, measured_waves=SAMPLES)
    for (name, mode), samples in results.items():
        wall, cpu, output, calls, extra, sizes = zip(*samples)
        report.setdefault(name, {})[mode] = dict(
            median_wave_ms=round(median(wall), 3), median_child_cpu_ms=round(median(cpu), 3),
            median_snapshot_bytes=median(sizes), total_brief_bytes=sum(output), adapter_calls=sum(calls),
            transient_busy_rows=sum(extra))
    for name in builds:
        for left, right in (("compact", "missing"), ("detailed", "compact")):
            pairs = zip(results[name, left], results[name, right])
            delta = median(a[0] - b[0] for a, b in pairs)
            report[name][f"paired_{left}_minus_{right}_ms"] = round(delta, 3)
    return report


def main():
    if sys.platform != "linux" or len(sys.argv) != 3:
        raise SystemExit("Linux usage: quota_cost.py V037 CANDIDATE")
    os.umask(0o077)
    signal.signal(signal.SIGALRM, expired)
    prior, candidate = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
    if prior.samefile(candidate):
        raise SystemExit("expected distinct builds")
    builds = dict(v037=prior, candidate=candidate)
    for count, callers in ((11, 1), (11, 4), (256, 1)):
        print(json.dumps(compare(builds, count, callers), separators=(",", ":")))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # Never echo paths, adapter data, process arguments or account details.
        raise SystemExit("quota benchmark failed") from None
