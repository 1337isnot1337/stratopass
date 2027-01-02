"""Offline Raft integration. Pass the compiled CLI as argv[1]."""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


cli = Path(sys.argv[1]).resolve()
box = "build:" + "ab" * 16
args = ["", "two words", "$HOME", "$(echo expanded)", "*", "a'b", "a\nb", "--provider"]
program = r"""
import os, sys
with open(sys.argv[1], "a") as runs:
    print(os.environ.get("ON_RAFT", "local"), file=runs)
sys.stdout.buffer.write(b"\0".join(map(os.fsencode, sys.argv[3:])))
sys.stderr.buffer.write(b"err\0\n")
sys.exit(int(sys.argv[2]))
"""
fake = r'''#!/usr/bin/env python3
import json, os, signal, subprocess, sys
from pathlib import Path

root = Path(__file__).parent
mode = os.environ["MODE"]
box = os.environ["BOX"]
args = sys.argv[1:]
with (root / "trace").open("a") as trace:
    print(json.dumps(args if mode != "batch" else args[:2]), file=trace)
if args == ["info", box]:
    if mode == "missing":
        sys.exit(1)
    # Also reject a contradictory reachable probe for a box still being created.
    phase = "creating" if mode in ("creating", "inconsistent") else "ready"
    health = {"creating": "unavailable", "expired": "unavailable", "probe-error": "unknown"}
    print(json.dumps(dict(box="other:" + "ab" * 16 if mode == "mismatch" else box,
                          provider="local" if mode == "other" else "cloudssh",
                          phase=phase, health=dict(status=health.get(mode, "reachable")))))
    sys.exit(0)
assert len(args) == 6 and args[:5] == ["exec", box, "--", "sh", "-c"]
if mode == "cancel":
    child = subprocess.Popen(args[3:], start_new_session=True)
    def stop(*_):
        os.killpg(child.pid, signal.SIGTERM)
        # Popen.wait() would deadlock on the lock held by the interrupted call.
        (root / "stopped").write_text(str(os.waitstatus_to_exitcode(os.waitpid(child.pid, 0)[1])))
        sys.exit(143)
    signal.signal(signal.SIGTERM, stop)
    child.wait()
receipt = json.loads(subprocess.check_output(args[3:], env=dict(os.environ, ON_RAFT="yes")))
if mode == "interrupted":
    os.kill(os.getpid(), signal.SIGTERM)
if mode == "corrupt":
    receipt["stdout_sha256"] = "0" * 64
if mode != "lost":
    print(json.dumps(receipt))
# A transport failure invalidates even a complete-looking receipt.
sys.exit(255 if mode == "disconnect" else 0)
'''


def check(mode, state, *, target=box, code=0):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        store = root / "state"
        runs = root / "runs"
        trace = root / "trace"
        trace.touch()
        (root / "raft").write_text(fake)
        (root / "raft").chmod(0o700)
        (root / "python3").symlink_to(sys.executable)
        (root / "sh").symlink_to("/bin/sh")
        env = dict(HOME=tmp, PATH=tmp, STRATO_STATE=str(store), MODE=mode, BOX=box)

        def invoke(*command):
            return subprocess.run([cli, *command], cwd=root, env=env, timeout=10,
                                  stdin=subprocess.DEVNULL, capture_output=True)

        result = invoke("run", "--provider", "raft", "-w", target, "--",
                        sys.executable, "-c", program, runs, str(code), *args)
        listing = invoke("list", "--json")
        assert listing.returncode == 0, listing
        [job] = json.loads(listing.stdout)
        assert (job["provider"], job["state"]) == ("raft", state), (mode, job, result)
        calls = [json.loads(line) for line in trace.read_text().splitlines()]
        if state == "blocked":
            assert calls == ([["info", box]] if target == box else []), calls
            assert result.returncode != 0 and not runs.exists(), result
            return
        info, execute = calls
        assert info == ["info", box] and execute[:-1] == ["exec", box, "--", "sh", "-c"], calls
        assert runs.read_text().splitlines() == ["yes"], mode
        if state == "unknown":
            assert result.returncode != 0 and not list(store.rglob("receipt.json")), result
            assert "stdout_dropped" not in job and "stderr_dropped" not in job
            return
        assert result.returncode == code, result
        assert job["timeout"] == 540, job
        [out] = store.rglob("stdout")
        assert job["stdout_dropped"] == job["stderr_dropped"] == 0
        assert not out.with_name("receipt.json").exists()
        assert out.read_bytes() == b"\0".join(map(os.fsencode, args))
        assert out.with_name("stderr").read_bytes() == b"err\0\n"


for target in ("build", box[:-1], box.upper(), "-" + box):
    check("invalid", "blocked", target=target)
for mode in ("missing", "mismatch", "other", "creating", "expired", "probe-error", "inconsistent"):
    check(mode, "blocked")
for mode in ("interrupted", "disconnect", "lost", "corrupt"):
    check(mode, "unknown")
check("normal", "done")
check("normal", "failed", code=7)


# Workers may see the same snapshot, file frames built in different buffers,
# or different files of identical size. Check the bytes each program received.
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    store = root / "state"
    (root / "raft").write_text(fake)
    (root / "raft").chmod(0o700)
    (root / "python3").symlink_to(sys.executable)
    (root / "sh").symlink_to("/bin/sh")
    env = dict(HOME=tmp, PATH=tmp, STRATO_STATE=str(store), MODE="batch", BOX=box)
    rows, expected = [], []
    for letter in ("a", "b"):
        (root / letter).write_bytes(bytes(range(256)) * 79 + letter.encode())
        program = f"import sys\ndata = sys.stdin.buffer.read()\nprint('{letter}', sys.argv[1], data[-1])"
        (root / (letter + ".py")).write_text(program + "\n#" + letter * 12000)
    for i, letter in enumerate("abaabb"):
        row = ["--provider", "raft", "-w", box, "--timeout", str(i + 20), "--tail", str(100 + i)]
        name = "b" if i == 2 else letter
        rows.append([*row, "--python", letter + ".py", "--stdin", name, "--", str(i)])
        expected.append(f"{letter} {i} {ord(name)}\n".encode())
        read = "import hashlib,sys;print(hashlib.sha256(open(sys.argv[1],'rb').read()).hexdigest())"
        rows.append([*row, "--file", name, "--", "python3", "-I", "-c", read, name])
        expected.append(sha256((root / name).read_bytes()).hexdigest().encode() + b"\n")
    (root / "batch.json").write_text(json.dumps(rows))
    result = subprocess.run([cli, "batch", "batch.json", "--json", "--jobs", "3"],
                            cwd=root, env=env, capture_output=True, timeout=35)
    assert result.returncode == 0 and not result.stderr, (result.returncode, result.stderr[:256])
    jobs = json.loads(result.stdout)
    assert len({row["id"] for row in jobs}) == len(jobs) == len(rows)
    assert (root / "trace").read_text().count('"exec"') == len(rows)
    for i, (job, output) in enumerate(zip(jobs, expected)):
        assert job["exit"] == 0 and job["state"] == "done" and job["timeout"] == 20 + i // 2
        assert (store / "jobs" / job["id"] / "stdout").read_bytes() == output

# Cancellation reaches Raft as SIGTERM, and the wrapper stops the program.
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    (root / "raft").write_text(fake)
    (root / "raft").chmod(0o700)
    (root / "python3").symlink_to(sys.executable)
    (root / "sh").symlink_to("/bin/sh")
    env = dict(HOME=tmp, PATH=tmp, STRATO_STATE=str(root / "state"), MODE="cancel", BOX=box)

    def invoke(*command):
        return subprocess.run([cli, *command], cwd=root, env=env, timeout=15,
                              stdin=subprocess.DEVNULL, capture_output=True)

    def await_file(name):
        deadline = time.monotonic() + 10
        while not ((root / name).exists() and (root / name).read_text()):
            assert time.monotonic() < deadline, name
            time.sleep(0.05)
        return int((root / name).read_text())

    sleeper = "import os,time\nopen('pid','w').write(str(os.getpid()))\ntime.sleep(30)"
    job = json.loads(invoke("submit", "--json", "--provider", "raft", "-w", box, "--",
                            sys.executable, "-c", sleeper).stdout)
    pid = await_file("pid")
    assert invoke("cancel", job["id"]).returncode == 0
    assert invoke("wait", job["id"]).returncode == 125
    assert await_file("stopped") in (143, -15)  # Some shells stay in front of the wrapper.
    deadline = time.monotonic() + 5
    while True:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        assert time.monotonic() < deadline, "program survived cancellation"
        time.sleep(0.05)
