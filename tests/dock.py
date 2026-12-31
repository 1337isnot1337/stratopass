"""Offline Dock integration. Pass the path to the compiled CLI as argv[1]."""
import json
import random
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
import subprocess
import sys

root = Path(__file__).resolve().parent
mode = (root / "mode").read_text()
args = sys.argv[1:]
with (root / "trace").open("a") as trace:
    print(json.dumps(args[:11]), file=trace)
name = "build.01"
job = name + ":" + "ab" * 16
if args == ["ls", "--json"]:
    print(json.dumps([dict(name=name, provider="codex", connected=False,
                           transport="ssh" if mode == "alias" else "portal",
                           environment=None if mode == "empty" else "env_01")]))
elif args[0] == "run":
    assert len(args) == 12 and args[:11] == ["run", "-w", name, "-d", "--json", "--for",
                                            "45s", "--", "python3", "-I", "-c"]
    assert any(json.loads(p.read_text())["state"] == "submitting" for p in root.rglob("meta.json"))
    if mode == "lost":
        sys.exit(255)
    if mode not in ("bad-id", "cancel", "mismatch", "wrapper-failed", "wrapper-timeout"):
        # Dock combines both streams. The wrapper emits the user's bytes in its receipt.
        output = subprocess.check_output(args[8:], cwd=root, stderr=subprocess.STDOUT, timeout=6)
        (root / "packet").write_bytes(output)
    print(json.dumps(dict(workspace=name, job=job + "/" if mode == "bad-id" else job)))
elif args == ["status", job, "--json"]:
    state, code = "completed", 0
    if mode == "mismatch":
        job = name + ":" + "ff" * 16
    elif mode == "wrapper-failed":
        state, code = "failed", 7
    elif mode == "wrapper-timeout":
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
    output = (root / "packet").read_bytes()
    if mode == "corrupt":
        obj = json.loads(output)
        obj["stderr_sha256"] = "0" * 64
        output = json.dumps(obj).encode()
    elif mode == "incomplete":
        output = output[:-12]
    elif mode == "extra-data":
        output += b"corrupt suffix"
    elif mode == "overflow":
        output += b" " * (4 * 1024 * 1024)
    elif mode == "empty-logs":
        output = b""
    sys.stdout.buffer.write(output)
    if mode == "failed-logs":
        sys.exit(255)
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
    env = dict(HOME=tmp, STRATO_STATE=str(root / "state"), PATH=tmp)
    (root / "python3").symlink_to(sys.executable)
    (root / "dock").write_text(FAKE)
    (root / "dock").chmod(0o700)
    program = r"""
import sys
assert sys.stdin.buffer.read(1) == b""
assert sys.argv[2:] == ["$HOME", "two words", "", "'quoted'", "--with", "openai"]
sys.stdout.buffer.write(b"dropabc\0\xffOUT")
sys.stderr.buffer.write(b"S\0\xfe")
sys.exit(int(sys.argv[1]))
"""
    argv = ["$HOME", "two words", "", "'quoted'", "--with", "openai"]
    opts = ["--json", "--provider", "dock", "-w", TARGET, "--timeout", "30"]
    (root / "mode").write_text("oversize")
    script = b"#" * (96 * 1024)
    for action in ("run", "submit"):
        args = [CLI, action, *opts, "--dry-run", "--script", "-"]
        result = subprocess.run(args, cwd=root, env=env, input=script, capture_output=True, timeout=15)
        assert result.returncode == 0, result
        plan = json.loads(result.stdout)
        assert plan["state"] == "planned" and plan["script"] is True, plan
        result = subprocess.run(args, cwd=root, env=env, input=script + b"#", capture_output=True, timeout=15)
        assert result.returncode == 125 and not result.stdout and result.stderr, result
    assert not (root / "trace").exists()
    assert not (root / "state" / "jobs").exists()

    job = invoke("run", *opts, "--", "echo", "".join(random.Random(42).choices([chr(c) for c in range(33, 127)], k=125000)))
    assert job["state"] == "blocked" and not (root / "trace").exists(), job

    invalid_logs = ["corrupt", "incomplete", "extra-data", "overflow", "empty-logs", "failed-logs"]
    cases = [("alias", "blocked", None), ("empty", "blocked", None),
             ("lost", "unknown", None), ("bad-id", "unknown", None),
             ("mismatch", "unknown", None), ("wrapper-failed", "unknown", None),
             ("wrapper-timeout", "unknown", None), ("normal", "done", 0),
             ("python", "failed", 7), ("timeout", "failed", 124), ("exit-130", "failed", 130)]
    for mode, expected, code in cases + [(m, "unknown", None) for m in invalid_logs]:
        (root / "mode").write_text(mode)
        (root / "trace").write_text("")
        args = [*opts, "--tail", "8"]
        if mode == "python":
            result = subprocess.run([CLI, "run", *args, "--python", "-", "--", str(code), *argv],
                                    cwd=root, env=env, input=program.encode(), capture_output=True, timeout=15)
            assert result.returncode == code and not result.stderr, result
            job = json.loads(result.stdout)
            assert job["script"] is True and job["python_script"] is True and job["argc"] == len(argv) + 1, job
            assert b"sys.stdin.buffer" not in result.stdout and b"two words" not in result.stdout
        else:
            job = invoke("run", *args, "--", "python3", "-c", program, str(code or 0), *argv)
        assert (job["state"], job["exit"]) == (expected, code), (mode, job)
        calls = trace()
        submits = [call for call in calls if call[0] == "run"]
        if expected == "blocked":
            assert calls == [["ls", "--json"]], calls
            continue
        assert len(submits) == 1, calls
        if mode in ("lost", "bad-id", "mismatch"):
            assert all(call[0] != "logs" for call in calls), calls
            continue
        status = invoke("status", job["id"], "--json")
        assert status["remote_id"] == JOB and status["state"] == expected, status
        directory = root / "state" / "jobs" / job["id"]
        if mode == "python":
            assert json.loads((directory / "meta.json").read_bytes()) == status == job
            assert not (directory / "script").exists() and not (directory / "request").exists()
        if expected == "unknown":
            assert "dock logs " + JOB in status["message"], status
            assert not (directory / "receipt.json").exists()
            if mode in invalid_logs:
                assert calls[-1] == ["logs", JOB], calls
            continue
        assert calls[-1] == ["logs", JOB], calls
        assert (directory / "stdout").read_bytes() == b"abc\0\xffOUT"
        assert (directory / "stderr").read_bytes() == b"S\0\xfe"
        assert status["stdout_dropped"] == 4 and status["stderr_dropped"] == 0

    (root / "mode").write_text("normal")
    (root / "trace").write_text("")
    (root / "work dir").mkdir()
    (root / "script").write_text('printf "%s\\n" "${PWD##*/}" "$@"\n')
    job = invoke("run", "--script", "script", "--cwd", "work dir", *opts, "--", *argv)
    assert job["state"] == "done", job
    out = root / "state" / "jobs" / job["id"] / "stdout"
    assert out.read_text().splitlines() == ["work dir", *argv], job

    (root / "mode").write_text("cancel")
    (root / "trace").write_text("")
    job = invoke("submit", *opts, "--", "true")
    deadline = time.monotonic() + 8
    while not (root / "ready").exists():
        assert time.monotonic() < deadline, job
        time.sleep(0.05)
    subprocess.run([CLI, "cancel", job["id"]], env=env, cwd=root, timeout=5, capture_output=True)
    subprocess.run([CLI, "wait", job["id"]], env=env, cwd=root, timeout=15, capture_output=True)
    result = invoke("status", job["id"], "--json")
    assert (result["state"], result["exit"]) == ("cancelled", 130), result
    assert trace().count(["cancel", JOB]) == 1
    assert ["logs", JOB] not in trace()
