"""Synthetic SSH capture benchmark for Linux. No SSH daemon or network is used.

The stand-in executes the actual remote command and relays both pipes. Wire bytes
count application payload only, excluding SSH framing, encryption and compression.
Wall time and wait4 CPU include the local stand-in and workload. Peak RSS is the
largest individual process high-water mark, potentially including launcher memory.
State size counts file contents, not allocated blocks, after the command exits.
"""

import argparse
import json
import os
from pathlib import Path
from statistics import median
import sys
import tempfile
import time


SAMPLES = 3
CAPTURE = 512
EXIT = 23
SIZES = {"stdout": 8 * 1024 * 1024, "stderr": 2 * 1024 * 1024}

# Each 64 KiB block has a distinct index followed by all 256 byte values.
PROGRAM = """import sys
for stream, first, count in [(sys.stdout.buffer, 0, 128), (sys.stderr.buffer, 128, 32)]:
    for i in range(first, first + count):
        stream.write(bytes([i]) * 65280 + bytes(range(256)))
raise SystemExit(23)
"""

# Keep the relay's memory bounded even in the two full-output runs.
SSH = r'''
import json, os, select, subprocess, sys
if sys.argv[-3:-1] != ["--", "synthetic"]:
    raise SystemExit("unexpected SSH destination")
home = os.environ["HOME"]
command = sys.argv[-1]
request = sys.stdin.buffer.read()
with open(os.path.join(home, "wire.json"), "x") as metrics:
    remote = subprocess.Popen(["/bin/sh", "-c", command], cwd=home,
                              env={"HOME": home, "PATH": os.defpath},
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    with remote.stdin:
        remote.stdin.write(request)
    pipes = {remote.stdout: sys.stdout.buffer, remote.stderr: sys.stderr.buffer}
    sizes = {sys.stdout.buffer: 0, sys.stderr.buffer: 0}
    while pipes:
        for source in select.select(pipes, [], [])[0]:
            chunk = source.read1(65536)
            if not chunk:
                del pipes[source]
                continue
            dest = pipes[source]
            sizes[dest] += dest.write(chunk)
    code = remote.wait()
    json.dump(dict(command_bytes=len(os.fsencode(command)), stdin_bytes=len(request),
                   stdout_bytes=sizes[sys.stdout.buffer], stderr_bytes=sizes[sys.stderr.buffer]),
              metrics)
raise SystemExit(code)
'''


def check_logs(state, job, bounded):
    folder = state / "jobs" / job["id"]
    stored = 0
    for name, size in SIZES.items():
        keep = CAPTURE if bounded else size
        dropped = job.get(name + "_dropped", 0)
        path = folder / name
        if type(dropped) is not int or dropped != size - keep or path.stat().st_size != keep:
            raise ValueError(f"wrong retained or dropped byte count for {name}")
        with path.open("rb") as log:
            for index in range(dropped // 65536, size // 65536):
                marker = index + (128 if name == "stderr" else 0)
                expected = bytes([marker]) * (min(keep, 65536) - 256) + bytes(range(256))
                if log.read(65536) != expected:
                    raise ValueError(f"incorrect saved {name} block {index}")
        stored += keep
    return stored


def sample(binary, bounded):
    with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        root = Path(tmp)
        state = root / "state"
        ssh = root / "ssh"
        ssh.write_text(f"#!{sys.executable} -I\n" + SSH)
        ssh.chmod(0o700)
        # A missing stand-in cannot fall through to the machine's real SSH client.
        env = {"HOME": tmp, "STRATO_STATE": str(state), "PATH": tmp}
        args = [binary, "run", "--json", "--provider", "ssh", "-w", "synthetic", "--timeout", "20"]
        if bounded:
            args += ["--capture", str(CAPTURE)]
        args += ["--", "python3", "-I", "-c", PROGRAM]
        actions = [(os.POSIX_SPAWN_OPEN, 0, os.devnull, os.O_RDONLY, 0),
                   (os.POSIX_SPAWN_DUP2, out.fileno(), 1),
                   (os.POSIX_SPAWN_DUP2, err.fileno(), 2)]
        start = time.perf_counter()
        pid = os.posix_spawn(binary, args, env, file_actions=actions)
        _, status, usage = os.wait4(pid, 0)
        wall = (time.perf_counter() - start) * 1000
        code = os.waitstatus_to_exitcode(status)
        err.seek(0)
        error = err.read(512)
        if code != EXIT or error:
            raise ValueError(f"{binary} capture={bounded} exited {code}, stderr={error!r}")
        out.seek(0)
        job = json.load(out)
        if (job["provider"] != "ssh" or job["state"] != "failed" or
                type(job["exit"]) is not int or job["exit"] != EXIT or
                job.get("capture", False) is not bounded or (bounded and job["tail"] != CAPTURE)):
            raise ValueError(f"incorrect SSH job status from {binary}")
        stored = check_logs(state, job, bounded)
        wire = json.loads((root / "wire.json").read_bytes())
        if bounded:
            if not wire["stdin_bytes"] or not wire["stdout_bytes"] or wire["stderr_bytes"]:
                raise ValueError("expected a wrapper on stdin and a receipt on stdout")
        elif wire["stdin_bytes"] or any(wire[k + "_bytes"] != size for k, size in SIZES.items()):
            raise ValueError("default SSH did not transfer both complete streams")
        request = wire["command_bytes"] + wire["stdin_bytes"]
        response = wire["stdout_bytes"] + wire["stderr_bytes"]
        # Check every trial against the raw output alone, a conservative lower
        # bound on either default run's bidirectional traffic.
        if bounded and 100 * (request + response) >= sum(SIZES.values()):
            raise ValueError("capture must reduce traffic by more than 99% including its request")
        state_bytes = sum(p.stat().st_size for p in state.rglob("*") if p.is_file())
        counts = dict(wire, request_bytes=request, response_bytes=response, wire_bytes=request + response,
                      log_bytes=stored, state_bytes=state_bytes,
                      stdout_dropped=job.get("stdout_dropped", 0), stderr_dropped=job.get("stderr_dropped", 0))
        return wall, (usage.ru_utime + usage.ru_stime) * 1000, usage.ru_maxrss, counts


def compare(baseline, candidate):
    cases = {"baseline_default": (baseline, False), "candidate_default": (candidate, False),
             "candidate_capture_512": (candidate, True)}
    runs = {name: [] for name in cases}
    for trial in range(SAMPLES + 1):
        for name in reversed(cases) if trial % 2 else cases:
            result = sample(*cases[name])
            if trial:
                runs[name].append(result)
    report = dict(synthetic=True, samples=SAMPLES, exit=EXIT, generated_bytes=SIZES,
                  capture_bytes_per_stream=CAPTURE,
                  scope="Local simulation including workload and relay. Wire bytes are uncompressed "
                        "payload only. State bytes are logical file sizes. Peak RSS is per process.")
    for name, rows in runs.items():
        wall, cpu, rss, counts = zip(*rows)
        report[name] = dict(binary=cases[name][0], median_wall_ms=round(median(wall), 3),
                            median_cpu_ms=round(median(cpu), 3), peak_rss_kib=max(rss),
                            **{k: median(row[k] for row in counts) for k in counts[0]})
    bounded = report["candidate_capture_512"]
    for name in ("baseline_default", "candidate_default"):
        full = report[name]
        if full["state_bytes"] <= bounded["state_bytes"]:
            raise ValueError(f"capture did not reduce logical storage vs {name}")
        report["vs_" + name] = dict(
            log_bytes_saved=full["log_bytes"] - bounded["log_bytes"],
            state_bytes_saved=full["state_bytes"] - bounded["state_bytes"],
            output_reduction_pct=round(100 * (1 - bounded["response_bytes"] / full["response_bytes"]), 4),
            wire_reduction_pct=round(100 * (1 - bounded["wire_bytes"] / full["wire_bytes"]), 4))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline")
    parser.add_argument("candidate")
    args = parser.parse_args()
    print(json.dumps(compare(os.path.abspath(args.baseline), os.path.abspath(args.candidate)),
                     separators=(",", ":")))
