"""Prune only old, successful local output in an isolated state directory."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

binary = Path(sys.argv[1]).resolve()

with tempfile.TemporaryDirectory() as tmp, ExitStack() as lock:
    store = Path(tmp) / "state"
    env = dict(os.environ, STRATO_STATE=str(store), HOME=tmp)

    def cli(*args, expected=0):
        result = subprocess.run([binary, *args], env=env, cwd=tmp, timeout=15,
                                stdin=subprocess.DEVNULL, capture_output=True, text=True)
        assert result.returncode == expected, result
        return result

    for args in ([], ["--apply"], ["--older-than"], ["--older-than", "1", "--force"],
                 ["--older-than", "1", "--older-than", "2"],
                 ["--older-than", "1", "--apply", "--apply"]):
        cli("prune", *args, expected=125)
    for value in ("0", "-1", "1d", "1.2", "2147483648", ""):
        cli("prune", "--older-than", value, "--apply", expected=125)
    assert not store.exists()

    def prune(*options):
        return json.loads(cli("prune", "--older-than", "60", *options, "--json").stdout)

    assert prune()["jobs"] == 0
    job = json.loads(cli("run", "--provider", "local", "--json", "--", sys.executable, "-I", "-c",
                         "import sys; print('hello'); print('oops', file=sys.stderr)").stdout)
    jobs = store / "jobs"
    target = jobs / job["id"]
    assert prune("--apply")["jobs"] == 0
    assert cli("logs", job["id"]).stdout == "hello\n"
    job.update(created_ms=10, started_ms=20, finished_ms=30)
    (target / "meta.json").write_text(json.dumps(job))
    (target / "artifact").write_bytes(b"keep")
    (target / "receipt.json").write_bytes(b"{}")
    size = sum((target / name).stat().st_size for name in ("stdout", "stderr"))

    protected = []

    def fixture(**fields):
        directory = jobs / f"{len(protected):016x}"
        # Use the default Windows mode to inherit the CLI's private ACL.
        directory.mkdir(mode=0o777 if os.name == "nt" else 0o700)
        meta = dict(job, id=directory.name)
        meta.update(fields)
        (directory / "meta.json").write_text(json.dumps(meta))
        (directory / "worker.lock").touch()
        (directory / "stdout").write_bytes(b"out")
        (directory / "stderr").write_bytes(b"err")
        protected.append(directory)
        return directory

    for state in ("failed", "unknown", "cancelled", "running", "awaiting_receipt"):
        fixture(state=state)
    for code in (None, False, "0", 0.0, 1, 4294967296):
        fixture(exit=code)
    for end in (None, 0, -1, "1", 1.1, 2**64 - 1, int(time.time() * 1000) + 60000):
        fixture(finished_ms=end)
    fixture(id=job["id"])
    fixture(logs_pruned="true")
    (fixture() / "meta.json").write_text("{")
    (fixture() / "worker.lock").unlink()
    # Adding a marker must never push the record past the 64 KiB read limit.
    large = fixture() / "meta.json"
    record = dict(json.loads(large.read_text()), note="")
    record["note"] = "x" * (65535 - len(json.dumps(record, separators=(",", ":"))))
    large.write_text(json.dumps(record, separators=(",", ":")))
    empty = fixture()
    (empty / "stdout").unlink()
    (empty / "stderr").unlink()
    silent = fixture()
    (silent / "stdout").write_bytes(b"")
    (silent / "stderr").write_bytes(b"")
    unsafe = fixture()
    (unsafe / "stderr").unlink()
    (unsafe / "stderr").mkdir()
    lock_path = fixture() / "worker.lock"
    if os.name == "nt":
        readonly = fixture() / "stderr"
        readonly.chmod(0o400)
    else:
        fixture().chmod(0o755)
        alias = fixture()
        outside = alias.rename(Path(tmp) / alias.name)
        alias.symlink_to(outside, target_is_directory=True)
        for name in ("stderr", "worker.lock", "meta.json"):
            path = fixture() / name
            path.rename(path.with_suffix(".saved"))
            path.symlink_to(path.with_suffix(".saved"))
        linked = fixture() / "stderr"
        os.link(linked, linked.with_suffix(".saved"))

    def snapshot():
        return {path: path.read_bytes() for directory in protected
                for path in directory.iterdir() if path.is_file()}

    original = snapshot()
    if os.name == "nt":
        # Match the native worker's zero sharing mode. Snapshot outside the lock.
        import _winapi
        handle = _winapi.CreateFile(str(lock_path), _winapi.GENERIC_READ | _winapi.GENERIC_WRITE,
                                    0, _winapi.NULL, _winapi.OPEN_EXISTING, 0, _winapi.NULL)
        lock.callback(_winapi.CloseHandle, handle)
    else:
        import fcntl
        locked = lock.enter_context(lock_path.open("r+b"))
        fcntl.flock(locked, fcntl.LOCK_EX)

    # A preview preserves the log checksum. Pruning removes it with the bytes.
    job["logs_sha256"] = "a" * 64
    (target / "meta.json").write_text(json.dumps(job))
    preview = dict(dry_run=True, older_than=60, jobs=1, files=2, bytes=size)
    assert prune() == preview
    assert "--apply" in cli("prune", "--older-than", "60").stdout
    assert json.loads(cli("status", job["id"], "--json").stdout) == job
    assert cli("result", job["id"]).stderr == "oops\n"
    assert prune("--apply") == dict(preview, dry_run=False)
    status = dict(job, logs_pruned=True)
    del status["logs_sha256"]
    for action in ("status", "result", "wait"):
        assert json.loads(cli(action, job["id"], "--json").stdout) == status
    for action in ("logs", "result", "wait"):
        result = cli(action, job["id"], expected=125)
        assert "pruned" in result.stderr and not result.stdout, result
    tail = cli("logs", job["id"], "--tail", "1", expected=125)
    assert "pruned" in tail.stderr and not tail.stdout, tail
    assert not (target / "stdout").exists() and not (target / "stderr").exists()
    assert (target / "artifact").read_bytes() == b"keep"
    assert (target / "receipt.json").read_bytes() == b"{}"
    assert prune("--apply") == dict(preview, dry_run=False, jobs=0, files=0, bytes=0)
    # Simulate a worker paused after publishing success but before unlocking.
    held_id = lock_path.parent.name
    assert json.loads(cli("status", held_id, "--json").stdout)["state"] == "done"
    assert "busy" in cli("result", held_id, expected=125).stderr
    with subprocess.Popen([binary, "wait", held_id], env=env, cwd=tmp, text=True,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as waiter:
        try:
            try:
                waiter.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                pass
            else:
                raise AssertionError(("wait returned before unlock", waiter.communicate()))
            lock.close()
            assert waiter.communicate(timeout=5) == ("out", "err")
            assert waiter.returncode == 0
        finally:
            if waiter.poll() is None:
                waiter.kill()
    assert snapshot() == original
    assert not cli("result", silent.name).stdout
    # Prove the lock alone kept this otherwise eligible job out of the scan.
    assert prune("--apply") == dict(preview, dry_run=False, bytes=6)
    assert not (lock_path.parent / "stdout").exists()

    # Simulate interruptions after marking the job and after removing one stream.
    partial = fixture(logs_pruned=True)
    plain = cli("logs", partial.name, expected=125)
    assert "pruned" in plain.stderr
    remaining = cli("logs", partial.name, "--tail", "1", expected=125)
    assert (remaining.stdout, remaining.stderr) == ("", plain.stderr), remaining
    assert prune() == dict(preview, bytes=6)
    (partial / "stdout").unlink()
    assert prune() == dict(preview, files=1, bytes=3)
    (partial / "stderr").write_bytes(b"")
    assert prune("--apply") == dict(preview, dry_run=False, files=1, bytes=0)
    assert not (partial / "stderr").exists()
    assert json.loads((partial / "meta.json").read_text())["logs_pruned"] is True

    # The marker and final newline fit exactly. Preview must not rewrite the record.
    path = fixture() / "meta.json"
    marked = dict(json.loads(path.read_bytes()), logs_pruned=True, message="")
    marked["message"] = "x" * (65535 - len(json.dumps(marked, separators=(",", ":"))))
    unmarked = dict(marked)
    del unmarked["logs_pruned"]
    original = json.dumps(unmarked, separators=(",", ":")).encode()
    path.write_bytes(original)
    assert prune() == dict(preview, bytes=6) and path.read_bytes() == original
    assert prune("--apply") == dict(preview, dry_run=False, bytes=6)
    saved = path.read_bytes()
    assert len(saved) == 65536 and saved.endswith(b"\n") and json.loads(saved) == marked
    if os.name == "nt":
        readonly.chmod(0o600)
