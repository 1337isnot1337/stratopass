"""Compare offline Linux batch input preflight.

Plan 256 local jobs sharing one 1 MiB script, or use --agent to measure
Codex agent preflight. With --files, plan 256 jobs sharing 16 files that
fill a 1 MiB request including framing. No jobs run. Input bytes count the
manifest and one copy of each file. Output bytes count the exact JSON plan.
The CLI's rchar and wchar count logical reads and writes, including startup.
Report null if procfs does not expose the counters.
Wall time covers launch through exit. CPU sums user and system time from
wait4. Omit RSS because wait4 can include Python's memory before exec and
the exited process no longer exposes VmHWM in /proc/<pid>/status.
"""
import argparse
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
import time


SIZE = 1024 * 1024
ROWS = 256
SAMPLES = 3


class PlanError(Exception):
    """Benchmark failures safe to report without paths or CLI output."""


def io_snapshot():
    try:
        data = Path("/proc/self/io").read_bytes()
        fields = dict(line.split(b": ") for line in data.splitlines())
        return int(fields[b"rchar"]), int(fields[b"wchar"]), len(data)
    except (OSError, KeyError, ValueError):
        return None, None, 0


def sample(binary, root, expected, role):
    # Even a regression in dry-run handling cannot find an installed provider.
    env = dict(HOME=str(root), PATH=str(root), STRATO_STATE=str(root / "state"))
    args = [binary, "batch", "batch.json", "--dry-run", "--json"]
    # A regular file lets the CLI finish without blocking on a full stdout pipe.
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        start = time.perf_counter()
        with subprocess.Popen(args, cwd=root, env=env, stdin=subprocess.DEVNULL,
                              stdout=output, stderr=errors) as cli:
            # Stop the timer at exit, before reaping or reading counters.
            os.waitid(os.P_PID, cli.pid, os.WEXITED | os.WNOWAIT)
            wall = (time.perf_counter() - start) * 1000
            # Linux adds the child's I/O to ours at reap. The only other read
            # counted between snapshots is the first snapshot itself.
            r0, w0, overhead = io_snapshot()
            _, status, usage = os.wait4(cli.pid, 0)
            r1, w1, _ = io_snapshot()
            cli.returncode = os.waitstatus_to_exitcode(status)
            reads = None if r0 is None or r1 is None else r1 - r0 - overhead
            writes = None if w0 is None or w1 is None else w1 - w0
        output.seek(0)
        if cli.returncode or os.fstat(errors.fileno()).st_size or output.read(len(expected) + 1) != expected:
            raise PlanError(f"{role} returned an unexpected batch plan (exit {cli.returncode})")
    if (root / "ran").exists() or (root / "state").exists():
        raise PlanError(f"{role} invoked a provider, ran a script or wrote job state during preflight")
    return wall, (usage.ru_utime + usage.ru_stime) * 1000, reads, writes


def compare(paths, agent=False, files=False):
    provider, mode, tail = ("codex-agent", "agent", 512) if agent else ("local", "local", 4096)
    runs = {name: [] for name in paths}
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        inputs = []
        size = 0
        if files:
            for i in range(16):
                name = f"part-{i:02}.bin"
                frame = SIZE // 16
                header = json.dumps([name, frame], separators=(",", ":")) + "\n"
                size += (root / name).write_bytes(bytes([i]) * (frame - len(header)))
                inputs.extend(["--file", name])
        else:
            inputs = ["--script", "script.sh"]
            size = (root / "script.sh").write_bytes(b': > "$HOME/ran"\n'.ljust(SIZE, b"#"))
        if agent:
            codex = root / "codex"
            codex.write_text('#!/bin/sh\n: > "$HOME/ran"\nexit 125\n')
            codex.chmod(0o700)
        # Distinct timeouts detect duplicated or reordered plans for the same path.
        argv = ["--", "never-run"] if files else []
        rows = [["--provider", provider, *inputs, "--timeout", str(i), *argv]
                for i in range(1, ROWS + 1)]
        manifest_bytes = (root / "batch.json").write_bytes(json.dumps(rows).encode("ascii"))
        plan = [dict(provider=provider, mode=mode, workspace="", timeout=i, tail=tail,
                     script=not files, argc=int(files), state="planned", exit=None) for i in range(1, ROWS + 1)]
        if files:
            for row in plan:
                row["files"] = 16
        expected = json.dumps(plan, sort_keys=True, separators=(",", ":")).encode("ascii") + b"\n"
        for trial in range(SAMPLES + 1):
            for name in (reversed(paths) if trial % 2 else paths):
                result = sample(paths[name], root, expected, name)
                if trial:
                    runs[name].append(result)
    report = dict(provider=provider, samples=SAMPLES, rows=ROWS, manifest_bytes=manifest_bytes,
                  input_bytes=manifest_bytes + size, output_bytes=len(expected))
    if files:
        report.update(files=16, file_bytes=size, framed_bytes=SIZE)
    else:
        report["script_bytes"] = SIZE
    for name, samples in runs.items():
        wall, cpu, reads, writes = zip(*samples)
        report[name] = dict(binary=name, median_wall_ms=round(median(wall), 3),
                            median_cpu_ms=round(median(cpu), 3),
                            median_cli_rchar_bytes=median(reads) if None not in reads else None,
                            median_cli_wchar_bytes=median(writes) if None not in writes else None)
    old, new = (report[k]["median_cli_rchar_bytes"] for k in ("baseline", "candidate"))
    if new and (files or (old and old >= ROWS * SIZE)) and new > 2 * SIZE + manifest_bytes:
        raise PlanError(f"repeated input read budget exceeded ({new} logical bytes)")
    return report


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Expected batch_scripts.py BASELINE CANDIDATE [--agent | --files]\n")


if __name__ == "__main__":
    parser = Parser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--agent", action="store_true", help="plan Codex agent jobs offline")
    mode.add_argument("--files", action="store_true", help="plan commands with 16 local files")
    args = parser.parse_args()
    if sys.platform != "linux":
        parser.exit(2, "Linux is required\n")
    try:
        paths = dict(baseline=args.baseline.resolve(strict=True), candidate=args.candidate.resolve(strict=True))
        report = compare(paths, args.agent, args.files)
    except PlanError as error:
        sys.exit(str(error))
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        sys.exit("Batch script benchmark failed")
    print(json.dumps(report, separators=(",", ":")))
