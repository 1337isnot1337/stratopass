"""Compare tiny programs' exact streams and exit status on one StratoPass provider.

Each invocation submits real jobs. Accuracy covers all attempts, including
unconfirmed submissions. The median measures completed 'run' calls, excluding
subsequent 'logs' reads. Token totals include only reported fields.
"""
import argparse
from base64 import b64decode
import json
from pathlib import Path
import statistics
import subprocess
import tempfile
import time
from typing import NamedTuple, Optional


DIRECT = ("codex", "ssh", "local", "dock", "raft", "colab", "colab-ssh", "gemini")
TOKENS = ("input_tokens", "output_tokens", "cached_input_tokens")


class Case(NamedTuple):
    name: str
    args: list
    stdout: bytes = b""
    stderr: bytes = b""
    code: int = 0
    stdin: Optional[bytes] = None


STDIN_SCRIPT = Case(
    "stdin-script", ["--script", "-", "--", "two words", "", "$HOME", "--flag"],
    b"<two words><><$HOME><--flag>", b"argc=4\n", 23,
    stdin=br'''if IFS= read -r line; then exit 99; fi
printf '<%s>' "$@"
printf 'argc=%s\n' "$#" >&2
exit 23
''')

# --capture 8 drops 17 of 25 bytes from stdout and 7 of 15 from stderr.
STDIN_PYTHON = Case(
    "stdin-python", ["--python", "-", "--", "two words", "", "$HOME", "--flag"],
    b"\xfftwo words\0\0$HOME\0--flag\n", b"argc=4 stdin=0\n", 37,
    stdin=br'''import sys
args = sys.argv[1:]
sys.stdout.buffer.write(b"\xff" + b"\0".join(arg.encode("ascii") for arg in args) + b"\n")
sys.stderr.buffer.write(f"argc={len(args)} stdin={len(sys.stdin.buffer.read())}\n".encode("ascii"))
sys.exit(37)
''')

BOTH_STREAMS_2300 = Case(
    "both-streams-2300", ["--script", "-"],
    bytes(range(256)) * 12, bytes(range(255, -1, -1)) * 10, 23,
    stdin=b'''python3 -I - <<'PY'
import sys
sys.stdout.buffer.write(bytes(range(256)) * 12)
sys.stderr.buffer.write(bytes(range(255, -1, -1)) * 10)
PY
exit 23
''')


def binary_stdin_case(script):
    args = ["-c", "", "two words", "it's $HOME", r"\*", "--stdin", "-"]
    data = bytes(range(256)) + b"\r\n\0"
    # The coding declaration exercises file execution in the packet runner.
    # Check the full input and argv even when --capture 0 discards both streams.
    script.write_text(rf'''# coding: utf-8
import sys
data = sys.stdin.buffer.read()
sys.stdout.buffer.write(data)
sys.stderr.buffer.write("\0".join(sys.argv[1:]).encode())
sys.exit(37 if data == bytes(range(256)) + b"\r\n\0" and sys.argv[1:] == {args!r} else 99)
''', encoding="utf-8")
    return Case("binary-stdin", ["--python", str(script), "--stdin", "-", "--", *args],
                data, "\0".join(args).encode(), 37, stdin=data)


def cases(script):
    script.write_text("""printf '%s:%s|%s\\n' "$#" "$1" "$2"\n""", encoding="utf-8")
    quoted = ["", "a b", "it's \"$HOME\"", "\\path\\*", "--flag", "a\nb"]
    sh = ["--", "/bin/sh", "-c"]
    py = ["--", "python3", "-I", "-c"]
    return [
        Case("ascii", sh + [r"printf 'hello\n'"], b"hello\n"),
        Case("empty", sh + [":"]),
        Case("binary", py + [r"import os;os.write(1,b'\x00\xff\r\n');os.write(2,b'\x80\0')"],
             b"\0\xff\r\n", b"\x80\0"),
        Case("nonzero", sh + ["printf before; printf error >&2; exit 23"], b"before", b"error", 23),
        Case("argv", sh + ["printf '%s\\n' \"$@\"", "sh", *quoted],
             ("\n".join(quoted) + "\n").encode()),
        Case("cwd", ["--cwd", "/", "--", "/bin/pwd"], b"/\n"),
        Case("script", ["--script", str(script), "--", "two words", ""], b"2:two words|\n"),
        Case("unicode", ["--", "printf", "%s", "雨 ☕"], "雨 ☕".encode()),
        Case("stderr", sh + ["printf warning >&2"], b"", b"warning"),
        Case("stdin_eof", py + ["import os;print(len(os.read(0,1)))"], b"0\n"),
    ]


def edge_cases():
    # Only load the reviewed probes distributed with this script.
    data = json.loads(Path(__file__).with_name("cases.json").read_text(encoding="utf-8"))
    return [Case(d["name"], ["--", *d["argv"]], b64decode(d["out"], validate=True),
                 b64decode(d["err"], validate=True), d["exit"]) for d in data]


def invoke(args, stdin=None):
    source = {"stdin": subprocess.DEVNULL} if stdin is None else {"input": stdin}
    return subprocess.run(args, capture_output=True, timeout=960, **source)


def run_case(command, case, iteration, account=None, provider=None, capture=None):
    row = {"case": case.name, "iteration": iteration, "state": "unknown", "usage": {}}
    if capture is None:
        # Receipt providers need room for both complete streams.
        command = command + ["--tail", str(max(512, len(case.stdout), len(case.stderr)))]
    started = time.monotonic()
    try:
        result = invoke(command + case.args, case.stdin)
        row["elapsed_ms"] = round((time.monotonic() - started) * 1000, 2)
        job = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return row
    if not isinstance(job, dict):
        return row
    state, job_id = job.get("state"), job.get("id")
    if isinstance(job_id, str) and job_id and not job_id.startswith("-"):
        row["id"] = job_id
    if account and (job.get("account") != account or job.get("provider") != provider):
        row["state"] = "target_changed"
        return row
    counts = job.get("usage")
    if isinstance(counts, dict):
        row["usage"] = {k: counts[k] for k in TOKENS if type(counts.get(k)) is int and counts[k] >= 0}
    if state in ("blocked", "awaiting_receipt", "cancelled"):
        row["state"] = state
    if state not in ("done", "failed") or "id" not in row or type(job.get("exit")) is not int:
        return row
    row.update(state=state, exit=job["exit"])
    mismatches = []
    if result.returncode != case.code or job["exit"] != case.code or state != ("failed" if case.code else "done"):
        mismatches.append("status")
    try:
        logs = invoke([command[0], "logs", job_id])
        if logs.returncode:
            mismatches.append("logs")
        else:
            # Full-stream jobs may omit counts. Requested or reported capture
            # needs both integers, even when the entire output fits.
            require_counts = capture is not None or job.get("capture") is True
            for stream in ("stdout", "stderr"):
                expected = getattr(case, stream)
                dropped = max(0, len(expected) - capture) if capture is not None else 0
                observed = job.get(stream + "_dropped", None if require_counts else 0)
                if (type(observed) is not int or observed != dropped or
                        getattr(logs, stream) != expected[dropped:]):
                    mismatches.append(stream)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        mismatches.append("logs")
    row["mismatches"] = mismatches
    return row


def summarize(provider, planned, rows):
    completed = [r for r in rows if "mismatches" in r]
    passed = sum(not r["mismatches"] for r in completed)
    usage = {}
    for key in TOKENS:
        values = [r["usage"][key] for r in rows if key in r["usage"]]
        usage[key] = {"reported": len(values), "total": sum(values) if values else None}
    reported = sum({"input_tokens","output_tokens"} <= r["usage"].keys() for r in rows)
    usage["status"] = ("reported" if reported == len(rows) else "partial" if any(r["usage"] for r in rows) else
                       "no_model_invocation" if provider in DIRECT else "unavailable")
    times = [r["elapsed_ms"] for r in completed]
    return {"provider": provider, "planned": planned, "attempted": len(rows),
            "completed": len(completed), "passed": passed,
            "accuracy": passed / len(rows) if rows else None,
            "completed_accuracy": passed / len(completed) if completed else None,
            "median_elapsed_ms": statistics.median(times) if times else None,
            "usage": usage, "results": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", help="path to stratopass")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--provider", choices=DIRECT + ("codex-agent", "claude"))
    target.add_argument("--account", help="use exactly one configured remote alias")
    parser.add_argument("-w", "--workspace")
    parser.add_argument("--extended", action="store_true", help="add 40 edge cases")
    parser.add_argument("--case", action="append", dest="names", metavar="NAME",
                        help="run only this case, repeat for multiple names "
                             "(stdin-script, stdin-python, binary-stdin and both-streams-2300 are opt-in). "
                             "The binary-stdin case requires --stdin support. For SSH use --capture N.")
    parser.add_argument("--capture", type=int, metavar="N",
                        help="check the last N bytes and exact dropped counts on a remote provider")
    parser.add_argument("--limit", type=int, help="maximum cases per repeat")
    parser.add_argument("--repeat", type=int, default=1)
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("--repeat must be positive")
    if args.capture is not None and not 0 <= args.capture <= 1048576:
        parser.error("--capture must be between 0 and 1048576")
    if args.account is not None:
        if args.workspace:
            parser.error("an account already selects a workspace")
        plan = invoke([args.binary, "run", "--account", args.account, "--dry-run", "--json", "--", "true"])
        if plan.returncode:
            parser.error("account preflight failed")
        args.provider = json.loads(plan.stdout)["provider"]
        target_args = ["--account", args.account]
    else:
        target_args = ["--provider", args.provider]
    command = [args.binary, "run", "--json", *target_args, "--timeout", "120"]
    if args.capture is not None:
        if args.provider == "local":
            parser.error("--capture requires a remote provider")
        option = "--capture" if args.provider in ("ssh", "codex") else "--tail"
        command += [option, str(args.capture)]
    if args.workspace:
        command += ["-w", args.workspace]
    rows = []
    with tempfile.TemporaryDirectory() as directory:
        suite = cases(Path(directory) / "tiny script.sh")
        if args.extended:
            suite += edge_cases()
        if args.names:
            by_name = {case.name: case for case in suite}
            by_name[STDIN_SCRIPT.name] = STDIN_SCRIPT
            by_name[STDIN_PYTHON.name] = STDIN_PYTHON
            by_name[BOTH_STREAMS_2300.name] = BOTH_STREAMS_2300
            if "binary-stdin" in args.names:
                by_name["binary-stdin"] = binary_stdin_case(Path(directory) / "binary stdin.py")
            unknown = set(args.names) - by_name.keys()
            if unknown:
                parser.error("unknown case(s) in selected suite: " + ", ".join(sorted(unknown)))
            suite = [by_name[name] for name in args.names]
        if args.limit is not None:
            if args.limit < 1:
                parser.error("--limit must be positive")
            suite = suite[:args.limit]
        planned = len(suite) * args.repeat
        for i in range(planned):
            row = run_case(command, suite[i % len(suite)], 1 + i // len(suite),
                           args.account, args.provider, args.capture)
            rows.append(row)
            if "mismatches" not in row or "logs" in row["mismatches"]:
                break
    report = summarize(args.provider, planned, rows)
    if args.capture is not None:
        report["capture_bytes_per_stream"] = args.capture
    if any(r["state"] == "target_changed" for r in rows):
        report["usage"]["status"] = "unavailable"
    print(json.dumps(report, separators=(",", ":")))
    return 0 if report["passed"] == planned else 1


if __name__ == "__main__":
    raise SystemExit(main())
