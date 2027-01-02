"""Signals, unreadable stdin and unsaved results in foreground runs."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time


cli = Path(sys.argv[1]).resolve()
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    env = dict(HOME=tmp, STRATO_STATE=str(root / "state"), PATH=os.environ["PATH"])
    local = ["run", "--provider", "local", "--timeout", "30"]

    def run(*args, **kw):
        return subprocess.run([cli, *args], cwd=root, env=env, capture_output=True, timeout=15, **kw)

    def alive(pid):
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False

    def interrupt(args, number, count=1):
        for old in root.glob("pid.*"):
            old.unlink()
        with subprocess.Popen([cli, *args], cwd=root, env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE,
                          preexec_fn=lambda: signal.signal(number, signal.SIG_DFL)) as process:
            end = time.monotonic() + 10
            while len(pids := [p.read_text() for p in root.glob("pid.*") if p.stat().st_size]) < count:
                assert time.monotonic() < end and process.poll() is None
                time.sleep(.02)
            process.send_signal(number)
            out, err = process.communicate(timeout=10)
        assert process.returncode == 130, (process.returncode, out, err)
        assert not any(alive(int(pid)) for pid in pids)
        return out

    sleeper = ["--", "sh", "-c", "echo $$ > pid.$$; exec sleep 30"]
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        interrupt([*local, *sleeper], number)
    assert {job["state"] for job in json.loads(run("list", "--json").stdout)} == {"cancelled"}

    row = [*local[1:], *sleeper]
    (root / "batch.json").write_text(json.dumps([row, row, row]))
    rows = json.loads(interrupt(["batch", "batch.json", "--jobs", "2", "--json"], signal.SIGINT, 2))
    assert [r["state"] for r in rows] == ["cancelled"] * 3 and "id" not in rows[2], rows

    # A nonblocking pipe is not end of input.
    read, write = os.pipe()
    os.set_blocking(read, False)
    os.write(write, b"echo one\n")
    with subprocess.Popen([cli, *local, "--script", "-"], cwd=root, env=env, stdin=read,
                          stdout=subprocess.PIPE) as process:
        time.sleep(.3)
        os.write(write, b"echo two\n")
        os.close(write)
        assert process.communicate(timeout=10)[0] == b"one\ntwo\n"
    os.close(read)

    directory = os.open(root, os.O_RDONLY)
    result = run(*local, "--stdin", "-", "--", "cat", stdin=directory)
    os.close(directory)
    assert result.returncode == 125 and b"--stdin" in result.stderr, result

    if os.geteuid():
        result = run(*local, "--", "sh", "-c", 'chmod 500 "$STRATO_STATE"/jobs/*')
        for job in (root / "state/jobs").iterdir():
            job.chmod(0o700)
        assert result.returncode == 125 and b"Do not resubmit. Check stratopass status" in result.stderr, result
