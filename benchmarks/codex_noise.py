"""Offline Linux comparison. Run python3 -I benchmarks/codex_noise.py V037 CANDIDATE.

Use trusted StratoPass builds. For v0.3.8 versus a streaming reader, append --tools.
For v0.3.9 versus a later streaming reader, use --streaming instead.
The only Codex executable on PATH runs the
generated packet locally. Its reports use synthetic data and no credentials.
Wall and child CPU times cover CLI launch through exit, including the stand-in,
wrapper and program. Exclude setup, one warmup per case/build and validation.
VmHWM samples the CLI alone at the last provider flush, before the provider exits. It misses post-exit peaks.
A verified program deliberately exits 23 and writes binary data to both pipes.
Truncated event streams must stay unconfirmed even after a valid receipt.
Report memory and timing without thresholds, and fail on incorrect outcomes.
"""
from hashlib import sha256
import json
import os
from pathlib import Path
import resource
from statistics import median
import subprocess
import sys
import tempfile
import time


SAMPLES = 3
LIMIT = 8 * 1024 * 1024
SMALL = b"mock-private-input\0\xff\n"
FULL = bytes(range(256)) * 4096
THREAD = "019abcde-1234-7123-8123-123456789abc"
CASES = {
    # Binary input, diagnostic bytes, optional final event stream size.
    "quiet": (SMALL, 0, 0),
    "chatter": (SMALL, 65536, 0),
    "stdin_limit": (FULL, 65536, 0),
    "stderr_limit": (SMALL, LIMIT, 0),
    "burst": (SMALL, 2 * LIMIT, 0),
    "full_stdout_with_burst": (SMALL, 2 * LIMIT, LIMIT),
    "truncated_stdout": (SMALL, 0, LIMIT + 1),
    "both_over": (SMALL, 2 * LIMIT, LIMIT + 1),
}
TOOLS = {
    "quiet": (SMALL, 0, 0, 0),
    "ordinary_tool": (SMALL, 0, 0, 64 * 1024),
    "large_tool": (SMALL, 0, 0, 6 * 1024 * 1024),
    "oversized_tool": (SMALL, 0, 0, 9 * 1024 * 1024),
    "oversized_line": (SMALL, 0, 0, 16 * 1024 * 1024),
}
PROGRAM = r"""import hashlib, sys
sys.stdout.buffer.write(hashlib.sha256(sys.stdin.buffer.read()).digest())
sys.stderr.buffer.write(b"job\0\xff\n")
sys.exit(23)
"""
CODEX = r"""
import json, os, subprocess, sys
from pathlib import Path

root = Path(os.environ["HOME"])
with (root / "calls").open("ab") as calls:
    calls.write(b"x")
if sys.argv[1:] != ["exec", "--cloud", "--json", "--effort", "low", "--skip-git-repo-check", "-"]:
    sys.exit(1)
prompt = sys.stdin.buffer.read()
_, marker, body = prompt.partition(b"python3 -I - <<'PY'\n")
packet, end, rest = body.partition(b"\nPY\n")
if not marker or not end or rest:
    sys.exit(1)
receipt = subprocess.check_output([sys.executable, "-I", "-"], input=packet, timeout=8).decode("ascii")

def event(kind, **fields):
    return json.dumps(dict(type=kind, **fields)).encode("ascii") + b"\n"

def fill(stream, count, block):
    if count < 0:
        sys.exit(1)
    while count:
        count -= stream.write(block[:count])
    stream.flush()

intro = event("thread.started", thread_id=os.environ["THREAD"]) + event("turn.started")
answer = event("item.completed", item=dict(type="agent_message", phase="final_answer", text=receipt))
answer += event("turn.completed", usage=dict(input_tokens=37, output_tokens=5, detail="mock-private"))
size = len(intro) + len(answer)
sys.stdout.buffer.write(intro)
sys.stdout.buffer.flush()
# Event-shaped diagnostics must never enter the JSONL parser or the job logs.
fill(sys.stderr.buffer, int(os.environ["NOISE"]), event("error", message="mock-private") * 1024)
tool = int(os.environ["TOOL"])
if tool:
    head = b'{"item":{"aggregated_output":"'
    end = b'","type":"command_execution"},"type":"item.completed"}\n'
    sys.stdout.buffer.write(head)
    if os.environ["BUILD_LOG"] == "1":
        # JSON-escaped line breaks and quotes at compiler-log density.
        line = '[142/503] Building CXX object "mock-private/CMakeFiles/core.dir/src/execute.cpp.o"\n'
        block = json.dumps(line)[1:-1].encode("ascii").ljust(128, b" ") * 384
    else:
        block = b"mock-private" * 4096
    fill(sys.stdout.buffer, tool, block)
    sys.stdout.buffer.write(end)
    size += len(head) + tool + len(end)
sys.stdout.buffer.write(answer)
# A complete receipt and turn fit in the retained prefix, even one byte over.
target = int(os.environ["EVENTS"]) or size
fill(sys.stdout.buffer, target - size, b" " * 65536)
pid = os.getppid()
with open(f"/proc/{pid}/status") as info:
    _, peak, unit = next(line.split() for line in info if line.startswith("VmHWM:"))
with (root / "metrics").open("x") as metrics:
    print(pid, peak, unit, target, file=metrics)
"""


def child_cpu():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def sample(binary, version, data, noise, events, tool_bytes=0, build_log=False):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        state = root / "state"
        tool = root / "codex"
        tool.write_text(f"#!{sys.executable} -IS\n" + CODEX, encoding="utf-8")
        tool.chmod(0o700)
        (root / "python3").symlink_to(sys.executable)
        env = dict(HOME=str(root), PATH=str(root), TMPDIR=str(root), STRATO_STATE=str(state),
                   THREAD=THREAD, NOISE=str(noise), EVENTS=str(events), TOOL=str(tool_bytes),
                   BUILD_LOG="1" if build_log else "0")
        args = [binary, "run", "--provider", "codex-agent", "--timeout", "5", "--json",
                "--stdin", "-", "--", "python3", "-I", "-c", PROGRAM]
        before = child_cpu()
        start = time.perf_counter()
        with subprocess.Popen(args, env=env, cwd=root, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as cli:
            try:
                out, err = cli.communicate(data, timeout=20)
            except subprocess.TimeoutExpired:
                cli.kill()
                raise
        wall = (time.perf_counter() - start) * 1000
        cpu = (child_cpu() - before) * 1000

        calls = root / "calls"
        if len(data) > len(FULL):
            if (cli.returncode != 125 or out or b"1 MiB" not in err or calls.exists()
                    or any((state / "jobs").glob("*"))):
                raise ValueError("oversize input reached dispatch")
            return
        pid, peak, unit, sent = (root / "metrics").read_text().split()
        if (calls.read_bytes() != b"x" or int(pid) != cli.pid or int(peak) <= 0 or unit != "kB"
                or (events and int(sent) != events)):
            raise ValueError("invalid provider measurement")
        job, = (state / "jobs").iterdir()
        meta = json.loads((job / "meta.json").read_bytes())
        # v0.3.7 rejects either overflow and records usage before checking truncation.
        prior = version == "v037"
        unknown = (events > LIMIT or (prior and noise > LIMIT)
                   or (version == "v038" and int(sent) > LIMIT) or tool_bytes >= 2 * LIMIT)
        expected = ("unknown", None, 125) if unknown else ("failed", 23, 23)
        if (err or b"mock-private" in out or json.loads(out) != meta or meta["id"] != job.name
                or meta["remote_id"] != THREAD or meta["provider"] != "codex-agent"
                or (meta["state"], meta["exit"], cli.returncode) != expected):
            raise ValueError("incorrect outcome")
        if unknown and not prior:
            if "usage" in meta:
                raise ValueError("incomplete usage")
        elif meta["usage"] != {"input_tokens": 37, "output_tokens": 5}:
            raise ValueError("incorrect usage")
        files = [job / name for name in ("stdout", "stderr", "receipt.json")]
        if unknown:
            if any(path.exists() for path in files) or "stdout_dropped" in meta or "stderr_dropped" in meta:
                raise ValueError("unconfirmed output published")
        elif (files[0].read_bytes() != sha256(data).digest() or files[1].read_bytes() != b"job\0\xff\n"
              or meta["stdout_dropped"] != 0 or meta["stderr_dropped"] != 0
              or (files[2].exists() and json.loads(files[2].read_bytes()) !=
                  {"stdout_dropped": 0, "stderr_dropped": 0})):
            raise ValueError("incorrect receipt")
        if any(b"mock-private" in p.read_bytes() for p in state.rglob("*") if p.is_file()):
            raise ValueError("diagnostic leaked")
        return wall, cpu, int(peak), int(sent), meta["state"], cli.returncode, "usage" in meta


def main():
    baseline = {(): "v037", ("--tools",): "v038", ("--streaming",): "v039"}.get(tuple(sys.argv[3:]))
    if len(sys.argv) < 3 or not baseline or sys.platform != "linux":
        raise SystemExit("Linux usage: codex_noise.py BASELINE CANDIDATE [--tools | --streaming]")
    tools = baseline != "v037"
    os.umask(0o077)
    prior, candidate = (Path(arg).resolve(strict=True) for arg in sys.argv[1:3])
    if prior.samefile(candidate):
        raise SystemExit("expected distinct builds")
    builds = {baseline: prior, "candidate": candidate}
    for name, binary in builds.items():
        sample(binary, name, FULL + b"x", 0, 0)
    report = dict(samples=SAMPLES, oversized_stdin_rejected_bytes=len(FULL) + 1)
    cases = TOOLS.copy() if tools else CASES
    if baseline == "v039":
        cases["build_log"] = (*TOOLS["large_tool"], True)
    for case, spec in cases.items():
        data, noise, events, *tool = spec
        samples = {name: [] for name in builds}
        for trial in range(SAMPLES + 1):
            for name in reversed(builds) if trial % 2 else builds:
                try:
                    row = sample(builds[name], name, *spec)
                except Exception:
                    raise SystemExit(f"Codex benchmark failed for {name} {case}") from None
                if trial:
                    samples[name].append(row)
        result = report[case] = dict(stdin_bytes=len(data), provider_stderr_bytes=noise)
        if tool:
            result["tool_bytes"] = tool[0]
        for name, rows in samples.items():
            wall, cpu, peak, sent, states, exits, usage = zip(*rows)
            result[name] = dict(state=states[0], cli_exit=exits[0], usage_saved=usage[0],
                                provider_stdout_bytes=median(sent),
                                median_wall_ms=round(median(wall), 3), median_child_cpu_ms=round(median(cpu), 3),
                                median_cli_hwm_kib=median(peak))
    large = "large_tool" if tools else "burst"
    report[large + "_growth_kib"] = {
        name: report[large][name]["median_cli_hwm_kib"] - report["quiet"][name]["median_cli_hwm_kib"]
        for name in builds
    }
    print(json.dumps(report, separators=(",", ":")))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("Codex benchmark setup or input check failed") from None
