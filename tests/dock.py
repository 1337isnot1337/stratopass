"""Offline Dock integration. Pass the path to the compiled CLI as argv[1]."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


CLI = Path(sys.argv[1]).resolve()
TARGET = "build.01"
JOB = TARGET + ":" + "ab" * 16
FAKE = r'''#!/usr/bin/env python3
import json
from pathlib import Path
import sys

root = Path(__file__).resolve().parent
mode = (root / "mode").read_text()
args = sys.argv[1:]
with (root / "trace").open("a") as trace:
    print(json.dumps(args), file=trace)
name = "build.01"
job = name + ":" + "ab" * 16
if args == ["ls", "--json"]:
    print(json.dumps([dict(name=name, provider="codex", connected=False,
                           transport="ssh" if mode == "alias" else "portal",
                           environment=None if mode == "empty" else "env_01")]))
elif args[0] == "run":
    assert any('"submitting"' in p.read_text() for p in root.rglob("*.json"))
    if mode == "lost":
        sys.exit(255)
    print(json.dumps(dict(workspace=name, job=job + "/" if mode == "bad-id" else job)))
elif args == ["status", job, "--json"]:
    state, code = "completed", 0
    if mode == "mismatch":
        job = name + ":" + "ff" * 16
    elif mode == "failed":
        state, code = "failed", 7
    elif mode == "timeout":
        state, code = "timed-out", 124
    elif mode == "cancel":
        (root / "ready").touch()
        if (root / "cancelled").exists():
            state, code = "cancelled", 130
        else:
            state, code = "running", None
    print(json.dumps(dict(job=job, state=state, exitCode=code)))
elif args == ["cancel", job]:
    (root / "cancelled").touch()
elif args == ["logs", job]:
    sys.stdout.buffer.write(b"both streams\x00\n")
else:
    sys.exit(99)
'''


def invoke(*args):
    r = subprocess.run([CLI, *args], cwd=root, env=env, capture_output=True, timeout=15)
    assert r.stdout, (args, r.returncode, r.stderr)
    return json.loads(r.stdout)


def trace():
    return [json.loads(line) for line in (root / "trace").read_text().splitlines()]


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    env = dict(os.environ, HOME=tmp, STRATO_STATE=str(root / "state"),
               PATH=tmp + os.pathsep + os.environ["PATH"])
    (root / "dock").write_text(FAKE)
    (root / "dock").chmod(0o700)
    argv = ["prog", "$HOME", "two words", "", "'quoted'", "--with", "openai"]
    args = ["--json", "--provider", "dock", "-w", TARGET, "--timeout", "30", "--", *argv]
    for mode, expected in [("alias", "blocked"), ("empty", "blocked"),
                           ("lost", "unknown"), ("bad-id", "unknown"),
                           ("mismatch", "unknown"), ("normal", "done"),
                           ("failed", "failed"), ("timeout", "failed")]:
        (root / "mode").write_text(mode)
        (root / "trace").write_text("")
        job = invoke("run", *args)
        assert job["state"] == expected, (mode, job)
        calls = trace()
        submits = [call for call in calls if call[0] == "run"]
        if expected == "blocked":
            assert calls == [["ls", "--json"]], calls
            continue
        assert submits == [["run", "-w", TARGET, "-d", "--json", "--for", "30s", "--", *argv]], calls
        if expected == "unknown":
            assert all(call[0] != "logs" for call in calls), calls
            continue
        status = invoke("status", job["id"], "--json")
        assert status["remote_id"] == JOB and status["state"] == expected, status
        assert calls[-1] == ["logs", JOB], calls
        assert any(job["id"] in p.parts and p.read_bytes() == b"both streams\x00\n"
                   for p in root.rglob("stdout"))

    (root / "mode").write_text("normal")
    (root / "trace").write_text("")
    (root / "work dir").mkdir()
    (root / "script").write_text('printf "%s\\n" "${PWD##*/}" "$@"\n')
    job = invoke("run", "--script", "script", "--cwd", "work dir", *args)
    assert job["state"] == "done", job
    [submission] = [c for c in trace() if c[0] == "run"]
    cmd = submission[submission.index("--") + 1:]
    result = subprocess.run(cmd, cwd=root, timeout=5, capture_output=True, check=True, text=True)
    assert result.stdout.splitlines() == ["work dir", *argv], result

    (root / "mode").write_text("cancel")
    job = invoke("submit", *args)
    deadline = time.monotonic() + 8
    while not (root / "ready").exists():
        assert time.monotonic() < deadline, job
        time.sleep(0.05)
    subprocess.run([CLI, "cancel", job["id"]], env=env, cwd=root, timeout=5, capture_output=True)
    subprocess.run([CLI, "wait", job["id"]], env=env, cwd=root, timeout=15, capture_output=True)
    result = invoke("status", job["id"], "--json")
    assert result["state"] == "cancelled", result
    assert trace().count(["cancel", JOB]) == 1
