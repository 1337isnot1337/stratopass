"""Replay 41 synthetic jobs offline on Linux. Use python3 -I benchmarks/failure_replay.py CLI.

Only the outcome counts come from the aggregate. The commands, receipts, usage,
order and failure mechanisms are fixtures. One lock per alias models local
contention. Both Gemini disconnects lose Enter confirmation, one after execution.
Times sum foreground CLI calls including stand-ins and their children, excluding
fixture setup and validation. Wire bytes count Codex prompts and Gemini pastes
once, excluding terminal framing, polling and replies. No performance thresholds.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

if sys.platform != "linux":
    raise SystemExit("failure_replay.py requires Linux")
import fcntl
import resource


SESSION = "1638d27f-21fe-49b3-89ce-ec8fa85aed61"
# Put unknown jobs early so the full counts must survive the ten-row display limit.
CASES = {
    "cloud": ["declined", "missing", "ambiguous", "ambiguous"] + ["ok"] * 17
             + ["error"] * 6 + ["error125", "busy"],
    "terminal": ["before", "after"] + ["ok"] * 8 + ["error", "busy"],
}
PROBE = r"""#!/bin/sh
set -eu
printf 'program %s\n' "$1" >> "$HOME/trace"
printf 'private-output %s\n' "$1"
printf 'private-error\n' >&2
exit "$2"
"""
CODEX = r"""
import base64, hashlib, json, os, subprocess, sys
from pathlib import Path

root = Path(os.environ["HOME"])
with (root / "trace").open("a") as trace:
    print("codex", file=trace)
mode, number = (root / "scenario").read_text().split()
prompt = sys.stdin.buffer.read()
(root / "wire").write_bytes(prompt)
_, marker, body = prompt.partition(b"python3 -I - <<'PY'\n")
packet, end, rest = body.partition(b"\nPY\n")
if not marker or not end or rest or sys.argv[1:3] != ["exec", "--cloud"]:
    sys.exit(1)

def event(kind, **fields):
    print(json.dumps(dict(type=kind, **fields)))

event("thread.started", thread_id="019abcde-1234-7123-8123-" + number.zfill(12))
event("turn.started")
if mode == "declined":
    answer = json.dumps(dict(error="private-refusal", executed=False))
else:
    answer = subprocess.check_output([sys.executable, "-I", "-"], input=packet, timeout=8).decode("ascii")
    if mode == "missing":
        row = json.loads(answer)
        del row["job"]
        answer = json.dumps(row)
    elif mode == "ambiguous":
        # A second, independently valid claim disagrees on exit. Never run the packet twice.
        other = dict(json.loads(answer), exit=73)
        body = "\n".join(str(other[k]) for k in ("job", "exit", "o", "od", "e", "ed"))
        other["h"] = base64.b64encode(hashlib.sha256(body.encode("ascii")).digest()).decode("ascii")
        answer += "\n" + json.dumps(other)
event("item.completed", item=dict(type="agent_message", phase="final_answer", text=answer))
event("turn.completed", usage=dict(input_tokens=37, output_tokens=5))
"""
TERMINAL = r"""#!/bin/sh
set -eu
cd "$HOME"
case "$0" in
    *agy) [ "$1" = --version ]; printf '1.6.4\n'; exit 0 ;;
esac
shift 5
case "$1" in
    new-session) printf 'remote workspace\n' >pane ;;
    display-message) printf 'stratopass idle @SESSION@\n' ;;
    set-option) : ;;
    capture-pane)
        /bin/cat pane
        if [ "$#" -gt 3 ]; then printf '0\n'; fi ;;
    load-buffer) echo paste >>trace; /bin/cat >wire ;;
    paste-buffer) printf '! %s\nactivated bash mode\n' "$(/bin/cat wire)" >pane ;;
    send-keys)
        case "$2" in
            -l) [ "$3" = '!' ]; printf '!\nactivated bash mode\n' >pane ;;
            Enter)
                echo enter >>trace
                read -r mode number <scenario
                [ "$mode" != before ] || exit 1
                /bin/sh -c "$(/bin/cat wire)" >pane
                [ "$mode" != after ] || exit 1 ;;
            *) exit 1 ;;
        esac ;;
    kill-server) : ;;
    *) exit 1 ;;
esac
""".replace("@SESSION@", SESSION)


def child_cpu():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def summary(success, failed, unknown, blocked):
    return dict(jobs=success + failed + unknown + blocked, success=success, program_failed=failed,
                unknown=unknown, blocked=blocked, possible_timeout=0, active=0, cancelled=0,
                awaiting_receipt=0, truncated=0)


def replay(binary, root):
    state = root / "state"
    env = dict(HOME=str(root), PATH=str(root), TMPDIR=str(root), STRATO_STATE=str(state),
               STRATO_ACCOUNTS=str(root / "accounts.json"), STRATO_CONFIG=str(root / "config.json"))
    (root / "python3").symlink_to(sys.executable)
    for name, source in (("probe", PROBE), ("codex", f"#!{sys.executable} -IS\n" + CODEX),
                         ("agy", TERMINAL), ("tmux", TERMINAL)):
        path = root / name
        path.write_text(source)
        path.chmod(0o700)
    trace, wire = root / "trace", root / "wire"
    trace.touch()
    deadline = time.monotonic() + 90
    metrics = {}

    def cli(action, *args, code=0):
        cpu = child_cpu()
        start = time.monotonic()
        if start >= deadline:
            raise TimeoutError("failure replay exceeded its overall budget")
        result = subprocess.run([binary, action, *args], cwd=root, env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=min(20, deadline - start))
        wall = time.monotonic() - start
        elapsed = child_cpu() - cpu
        if result.returncode != code or result.stderr:
            raise ValueError(f"unexpected {action} exit or diagnostic (exit {result.returncode})")
        if action != "accounts":
            row = metrics.setdefault(action, dict(calls=0, wall_ms=0, child_cpu_ms=0, stdout_bytes=0))
            row["calls"] += 1
            row["wall_ms"] += 1000 * wall
            row["child_cpu_ms"] += 1000 * elapsed
            row["stdout_bytes"] += len(result.stdout)
        return result.stdout

    cli("accounts", "add", "cloud", "--provider", "codex-agent", "--bin", root / "codex")
    cli("accounts", "add", "terminal", "--provider", "gemini", "--bin", root / "agy", "-w", SESSION)
    providers = {"cloud": "codex-agent", "terminal": "gemini"}
    expected_trace = []
    wire_bytes = dict.fromkeys(providers.values(), 0)
    jobs = set()
    for account, modes in CASES.items():
        provider = providers[account]
        for mode in modes:
            number = str(len(jobs) + 1)
            (root / "scenario").write_text(f"{mode} {number}\n")
            wire.write_bytes(b"")
            exit_code = {"ok": 0, "error": 23, "error125": 125}.get(mode)
            expected = "blocked" if mode == "busy" else "unknown"
            if exit_code is not None:
                expected = "failed" if exit_code else "done"
            code = 125 if exit_code is None else exit_code
            args = ("run", "--account", account, "--timeout", "5", "--json", "--",
                    "probe", number, str(exit_code or 0))
            if mode == "busy":
                with (root / ".slots" / f"{account}.lock").open("r+b") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    job = json.loads(cli(*args, code=code))
            else:
                job = json.loads(cli(*args, code=code))
                expected_trace.extend(["codex"] if account == "cloud" else ["paste", "enter"])
                if mode not in ("declined", "before"):
                    expected_trace.append("program " + number)
            if (job["id"] in jobs or (job["provider"], job["account"], job["state"], job["exit"])
                    != (provider, account, expected, exit_code)):
                raise ValueError(f"unexpected {provider} {mode} outcome")
            jobs.add(job["id"])
            if mode == "missing" and "expected job ID absent" not in job["message"]:
                raise ValueError("missing ID diagnostic")
            size = wire.stat().st_size
            if (size == 0) != (mode == "busy") or size >= 128 * 1024:
                raise ValueError("unexpected dispatch size")
            wire_bytes[provider] += size
            brief = f"{expected}\t{exit_code if exit_code is not None else '-'}\n".encode()
            if cli("result", job["id"], "--brief", code=code) != brief:
                raise ValueError(f"unexpected {mode} brief result")
            directory = state / "jobs" / job["id"]
            if exit_code is None:
                if any((directory / name).exists() for name in ("stdout", "stderr", "receipt.json")):
                    raise ValueError("unverified logs published")
            elif ((directory / "stdout").read_bytes() != f"private-output {number}\n".encode()
                  or (directory / "stderr").read_bytes() != b"private-error\n"):
                raise ValueError("verified logs changed")
            if trace.read_text().splitlines() != expected_trace:
                raise ValueError(f"unexpected {provider} {mode} dispatch or execution count")

    raw = cli("health", "--json")
    report = json.loads(raw)
    cloud, terminal = summary(17, 7, 4, 1), summary(8, 1, 2, 1)
    observed = trace.read_text().splitlines()
    reasons = dict(provider_declined=1, remote_precondition_failed=0, receipt_unconfirmed=3,
                   terminal_input_unconfirmed=2, account_slot_busy=2)
    if (report["overall"] != summary(25, 8, 6, 2)
            or report["accounts"] != dict(cloud=cloud, terminal=terminal)
            or report["providers"] != {"codex-agent": cloud, "gemini": terminal}
            or report["account_slot_busy_counts"] != dict(cloud=1, terminal=1)
            or report["reason_counts"] != reasons
            or not report["recent_failures_truncated"] or len(report["recent_failures"]) != 10
            or b"private-" in raw or observed != expected_trace):
        raise ValueError("unexpected health totals, diagnostics or extra dispatch")
    for key, value in (("input_tokens", 37), ("output_tokens", 5)):
        counts = dict(known=28, unknown=0, total=28 * value, mean=value)
        if report["account_codex_usage"]["cloud"][key] != counts:
            raise ValueError("completed Codex turn missing from token counts")
    for row in metrics.values():
        for key in ("wall_ms", "child_cpu_ms"):
            row[key] = round(row[key], 3)
    return dict(overall=report["overall"], reason_counts=report["reason_counts"], cli=metrics,
                codex_calls=observed.count("codex"), gemini_enters=observed.count("enter"),
                executions=sum(line.startswith("program ") for line in observed), wire_bytes=wire_bytes)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Linux usage: failure_replay.py CLI")
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(replay(Path(sys.argv[1]).resolve(strict=True), Path(tmp).resolve()), sort_keys=True))
