"""Multi-job queries using saved metadata and a simulated worker lock."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


binary = Path(sys.argv[1]).resolve()

with tempfile.TemporaryDirectory() as tmp:
    state = Path(tmp) / "state"
    runtime = ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH")
    env = {key: os.environ[key] for key in runtime if key in os.environ}
    env.update(HOME=tmp, USERPROFILE=tmp, TEMP=tmp, TMP=tmp, STRATO_STATE=str(state))
    options = dict(cwd=tmp, env=env, stdin=subprocess.DEVNULL,
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def check(*args, code=0, output=b""):
        p = subprocess.run([binary, *args], timeout=10, **options)
        assert (p.returncode, p.stdout, p.stderr) == (code, output, b""), p

    def reject(*args):
        p = subprocess.run([binary, *args], timeout=5, **options)
        assert p.returncode == 125 and not p.stdout and p.stderr, p

    ids = [f"{n:016x}" for n in range(257)]
    first, second, last = ids[:3]
    for action in ("status", "wait"):
        reject(action, "--brief")
        reject(action, first, ids[1])
        reject(action, first, ids[1], "--brief")
    assert not state.exists()

    # Create a private root with the platform's normal permissions.
    check("list", "--json", output=b"[]\n")
    jobs = state / "jobs"

    def save(job, outcome="done", code=0, *, provider="local", **data):
        directory = jobs / job
        directory.mkdir(mode=0o777 if os.name == "nt" else 0o700, exist_ok=True)
        row = dict(id=job, provider=provider, state=outcome, exit=code, **data)
        tmp_file = directory / "pending"
        tmp_file.write_text(json.dumps(row), encoding="utf-8")
        tmp_file.replace(directory / "meta.json")

    for job in ids:
        save(job)
    reject("status", *ids, "--brief")
    reject("wait", first, first, "--brief")
    reject("status", first, "../escape", "--brief")
    reject("status", first, second, "--brief", "--json")
    reject("wait", first, "--tail", "1", "--brief")
    reject("result", first, second, "--brief")
    reject("cancel", first, second, "--brief")
    check("status", *ids[:256], "--brief",
          output=b"done\t0\n" * 256)

    save(first, "failed", 17, message="private", stdout_dropped=9, input_cleanup_pending=True)
    save(second, "cancelled", None)
    script = jobs / first / "script"
    script.write_bytes(b"private")
    for stream in ("stdout", "stderr"):
        (jobs / first / stream).mkdir()
    one = "failed\t17\t9\t0\n".encode()
    two = "cancelled\t-\n".encode()
    if os.name == "nt":
        # One blocked deletion must not prevent other cleanup or truncate a local exit to 8 bits.
        save(last, "failed", 256)
        request = jobs / first / "request"
        request.touch()
        with script.open("rb"):  # No FILE_SHARE_DELETE
            check("wait", last, first, "--brief", output=b"failed\t256\n" + one, code=256)
            assert not request.exists()
            assert json.loads((jobs / first / "meta.json").read_bytes())["input_cleanup_pending"] is True
    check("status", second, first, "--brief", output=two + one)
    assert not script.exists()
    assert "input_cleanup_pending" not in json.loads((jobs / first / "meta.json").read_bytes())
    check("status", first, "--brief", output=one)
    check("wait", first, second, "--brief", output=one + two, code=17)
    check("wait", second, first, "--brief", output=two + one, code=130)

    remote = ids[3]
    save(remote, "unknown", None, provider="claude")
    check("status", remote, first, "--brief", output=b"unknown\t-\n" + one)
    check("wait", remote, first, "--brief", output=b"unknown\t-\n" + one, code=125)
    check("wait", first, remote, "--brief", output=one + b"unknown\t-\n", code=17)
    check("status", remote, output=f"{remote}\tclaude\tunknown\tnull\n".encode())
    reject("wait", remote)
    for action, code in (("status", 0), ("wait", 125)):
        p = subprocess.run([binary, action, remote, "--json"], timeout=5, **options)
        assert p.returncode == code and not p.stderr and json.loads(p.stdout)["state"] == "unknown", p
        reject(action, remote, first, "--json")

    save(last, "running", None)
    lock = jobs / last / "worker.lock"
    check("wait", last, first, "--brief", output=b"unknown\t-\n" + one, code=125)
    assert json.loads((jobs / last / "meta.json").read_bytes())["state"] == "unknown"
    save(last, "running", None)
    lock.unlink()

    if os.name != "nt":
        lock.symlink_to(script)
        reject("status", first, last, "--brief")
        lock.unlink()

    # An open writer conflicts with FILE_SHARE_READ on Windows.
    with lock.open("wb") as owner:
        if os.name != "nt":
            import fcntl
            fcntl.flock(owner, fcntl.LOCK_EX)
        check("status", last, first, "--brief", output=b"running\t-\n" + one)
        save(second, "failed", 0)
        reject("status", first, second, "--brief")
        reject("wait", "invalid", last, "--brief")
        reject("wait", last, second, "--brief")
        reject("wait", last, "ffffffffffffffff", "--brief")
        with subprocess.Popen([binary, "wait", first, last, "--brief"], **options) as waiter:
            try:
                try:
                    waiter.wait(timeout=0.3)
                except subprocess.TimeoutExpired:
                    pass
                else:
                    raise AssertionError(("returned before unlock", waiter.communicate()))
                save(last)
                owner.close()
                assert waiter.communicate(timeout=5) == (one + "done\t0\n".encode(), b"")
                assert waiter.returncode == 17
            finally:
                if waiter.poll() is None:
                    waiter.kill()
    check("status", last, "--brief", output=b"done\t0\n")

    # Losing a report is a CLI failure even for a successful job. Saved results survive.
    (jobs / last / "stdout").write_bytes(b"ok\n")
    (jobs / last / "stderr").write_bytes(b"")
    for args in (("status", first, last, "--brief"), ("wait", first, last, "--brief"),
                 ("status", last), ("wait", last), ("wait", last, "--brief"),
                 ("status", last, "--json"), ("wait", last, "--json")):
        reader, writer = os.pipe()
        os.close(reader)
        with os.fdopen(writer, "wb") as sink:
            p = subprocess.run([binary, *args], timeout=5, **dict(options, stdout=sink))
        assert p.returncode == 125 and b"cannot write job output" in p.stderr, p
    check("wait", last, output=b"ok\n")
