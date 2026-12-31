"""Offline Linux CLI workloads. Supply v0.2.0 and the candidate, in that order.

Each sample sums launch-to-exit wall time and wait4 CPU across serial commands.
Peak RSS is the largest single-process reading, including any inherited launcher
memory. State bytes count regular file contents after completion, excluding
fixtures. Only fidelity failures are fatal. Compare timings on the same host.
The submit/wait sample records end-to-end wall time only. Linux wait4 on
either CLI misses the detached worker's CPU and memory usage.
"""

import argparse
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import tempfile
import time


LOCAL = ["--provider", "local", "--timeout", "10"]
SAMPLES = 3
BURST = 24


class WorkloadError(ValueError):
    """A fidelity check failed. Only include fixed workload labels and exit codes."""


def measure(binary, env, args, code, stdout, stderr):
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        actions = [(os.POSIX_SPAWN_OPEN, 0, os.devnull, os.O_RDONLY, 0),
                   (os.POSIX_SPAWN_DUP2, out.fileno(), 1),
                   (os.POSIX_SPAWN_DUP2, err.fileno(), 2)]
        start = time.perf_counter()
        pid = os.posix_spawn(binary, [binary, *args], env, file_actions=actions)
        _, status, usage = os.wait4(pid, 0)
        wall = time.perf_counter() - start
        actual = os.waitstatus_to_exitcode(status)
        if actual != code:
            raise WorkloadError(f"{args[0]} exited {actual}, expected {code}")
        out.seek(0)
        err.seek(0)
        if err.read() != stderr:
            raise WorkloadError(f"{args[0]} stderr mismatch")
        if args[0] == "status":
            job = json.load(out)
            if type(job["exit"]) is not int or any(job[key] != value for key, value in stdout.items()):
                raise WorkloadError("incorrect job status")
        elif out.read() != stdout:
            raise WorkloadError(f"{args[0]} stdout mismatch")
        return wall * 1000, (usage.ru_utime + usage.ru_stime) * 1000, usage.ru_maxrss


def workloads(root):
    # Independent invocations model a sequence of quick checks outside batch.
    commands = []
    for i in range(BURST):
        label = f"package {i}"
        code = 1 if i % 6 == 5 else 0
        body = r"""printf 'checking %s\n' "$1"; printf 'test %s\n' "$2" >&2; exit "$2" """
        commands.append((["--", "/bin/sh", "-c", body, "sh", label, str(code)], code,
                         f"checking {label}\n".encode(), f"test {code}\n".encode()))
    yield "shell_burst", commands, {}

    # Cross pipe and replay buffer boundaries with distinct, non-UTF-8 streams.
    stdout = bytes(range(256)) * 4096 + b"\x00end"
    stderr = bytes(reversed(range(256))) * 512 + b"\xff"
    (root / "out").write_bytes(stdout)
    (root / "err").write_bytes(stderr)
    args = ["--cwd", str(root), "--", "/bin/sh", "-c", "cat out && cat err >&2 && exit 23"]
    yield "binary", [(args, 23, stdout, stderr)], {"payload_bytes": len(stdout) + len(stderr)}

    for kib in (1, 256):
        path = root / "check.sh"
        body = b"""printf '%s\\n' "$1"; printf '%s' "$2" >&2\n"""
        size = kib * 1024
        line = b"# generated check\n"
        padding = (line * (size // len(line) + 1))[:size - len(body) - 1]
        path.write_bytes(padding + b"\n" + body)
        args = ["--script", str(path), "--", "two words", "$HOME"]
        yield f"script_{kib}k", [(args, 0, b"two words\n", b"$HOME")], {"script_bytes": size}


def trial(binary):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for name, commands, sizes in workloads(root):
            state = root / name
            env = {"HOME": tmp, "PATH": os.defpath, "STRATO_STATE": str(state)}
            runs = [measure(binary, env, ["run", *LOCAL, *args], code, out, err)
                    for args, code, out, err in commands]
            state_bytes = sum(p.stat().st_size for p in state.rglob("*") if p.is_file())
            yield name, runs, dict(sizes, state_bytes=state_bytes)

            # Every job has unique stdout. Match saved logs without relying on
            # directory order or timestamp resolution for successive jobs.
            expected = {out: (code, err) for _, code, out, err in commands}
            queries = []
            for job in (state / "jobs").iterdir():
                out = (job / "stdout").read_bytes()
                if out not in expected:
                    raise WorkloadError(f"unexpected saved stdout in {name}")
                code, err = expected.pop(out)
                if (job / "stderr").read_bytes() != err or (job / "script").exists():
                    raise WorkloadError(f"incorrect saved files in {name}")
                if name == "shell_burst":
                    fields = dict(id=job.name, provider="local", state="failed" if code else "done", exit=code)
                    queries.append(measure(binary, env, ["status", job.name, "--json"], 0, fields, b""))
                if name == "binary":
                    for verb, result in (("logs", 0), ("result", code)):
                        replay = measure(binary, env, [verb, job.name], result, out, err)
                        yield verb, [replay], sizes
            if expected:
                raise WorkloadError(f"missing jobs in {name}")
            if queries:
                yield "status", queries, {}


def submit_wait(binary):
    # Give wait a chance to observe the running worker. Either scheduling
    # order is valid, so only check the final state, bytes and return code.
    body = r"""sleep 0.01 || exit 90; printf 'work\000done\n'; printf 'warning\n' >&2; exit 17"""
    with tempfile.TemporaryDirectory() as tmp:
        env = {"HOME": tmp, "PATH": os.defpath, "STRATO_STATE": str(Path(tmp) / "state")}
        options = dict(env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=15)
        start = time.perf_counter()
        submitted = subprocess.run([binary, "submit", *LOCAL, "--", "/bin/sh", "-c", body],
                                   check=True, **options)
        job_id = submitted.stdout.decode("ascii").strip()
        result = subprocess.run([binary, "wait", job_id], **options)
        elapsed = (time.perf_counter() - start) * 1000
        if submitted.stderr or (result.returncode, result.stdout, result.stderr) != (
                17, b"work\0done\n", b"warning\n"):
            raise WorkloadError("incorrect submit/wait result")
        fields = dict(id=job_id, provider="local", state="failed", exit=17)
        measure(binary, env, ["status", job_id, "--json"], 0, fields, b"")
        return elapsed


def summarize(samples):
    runs, sizes = zip(*samples)
    return dict(commands=len(runs[0]),
                median_wall_ms=round(median(sum(wall for wall, _, _ in run) for run in runs), 3),
                median_cpu_ms=round(median(sum(cpu for _, cpu, _ in run) for run in runs), 3),
                peak_rss_kib=max(rss for run in runs for _, _, rss in run),
                **{key: median(size[key] for size in sizes) for key in sizes[0]})


def compare(paths):
    samples = [{} for _ in paths]
    detached = [[] for _ in paths]
    for iteration in range(SAMPLES + 1):
        order = range(len(paths))
        for i in (reversed(order) if iteration % 2 else order):
            for name, runs, sizes in trial(paths[i]):
                if iteration:  # discard one warmup per binary
                    samples[i].setdefault(name, []).append((runs, sizes))
            elapsed = submit_wait(paths[i])
            if iteration:
                detached[i].append(elapsed)
    for cases, wall in zip(samples, detached):
        yield {"samples": SAMPLES,
               "submit_wait": {"commands": 2, "median_wall_ms": round(median(wall), 3)},
               **{name: summarize(rows) for name, rows in cases.items()}}


class WorkloadParser(argparse.ArgumentParser):
    def error(self, message):
        # The default parser quotes unexpected arguments, including paths.
        super().error("expected baseline and candidate executables")


if __name__ == "__main__":
    parser = WorkloadParser(description=__doc__)
    parser.add_argument("baseline")
    parser.add_argument("candidate")
    options = parser.parse_args()
    try:
        for report in compare([os.path.abspath(options.baseline), os.path.abspath(options.candidate)]):
            print(json.dumps(report, separators=(",", ":")))
    except WorkloadError as error:
        raise SystemExit(str(error)) from None
    except Exception:
        # Process, file and decoding exceptions can include argv, job IDs or raw output.
        raise SystemExit("workload benchmark failed") from None
