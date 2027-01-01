"""Check metadata-only run, list, status, wait and result output on POSIX."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


binary = Path(sys.argv[1]).resolve(strict=True)

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp).resolve()
    store = root / "state"
    env = {key: os.environ[key] for key in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH") if key in os.environ}
    env.update(HOME=str(root), PATH=str(root), STRATO_STATE=str(store))

    def cli(*args, code=0):
        result = subprocess.run([binary, *args], cwd=root, env=env, timeout=5,
                                stdin=subprocess.DEVNULL, capture_output=True)
        assert result.returncode == code, result
        return result

    def brief(job, line, code):
        for action in ("wait", "status", "result"):
            result = cli(action, job, "--brief", code=0 if action == "status" else code)
            assert (result.stdout, result.stderr) == (line, b""), result

    # Wait first, without assuming whether the worker has already finished.
    child = "import os; os.write(1, b'out'); os.write(2, b'err'); raise SystemExit(23)"
    submitted = cli("submit", "--provider", "local", "--", sys.executable, "-I", "-S", "-c", child)
    job = submitted.stdout.decode().strip()
    brief(job, b"failed\t23\n", 23)
    listing = cli("list", "--brief")
    assert (listing.stdout, listing.stderr) == (f"{job}\tfailed\t23\n".encode(), b""), listing
    logs = cli("logs", job)
    assert (logs.stdout, logs.stderr) == (b"out", b"err"), logs

    def reject(*args):
        result = cli(*args, code=125)
        assert not result.stdout and result.stderr, result

    for action in ("status", "wait", "result"):
        reject(action, job, "--brief", "--json")
        reject(action, job, "--tail", "1", "--brief")
    reject("result", job, "--brief", "--require-complete")
    reject("logs", job, "--brief")
    reject("cancel", job, "--brief")
    reject("collect", job, "-", "--brief")
    reject("list", "--brief", "--tail", "1")
    for action in ("run", "submit"):
        reject(action, "--provider", "local", "--dry-run", "--brief", "--", sys.executable)

    local = ["--provider", "local", "--", sys.executable, "-I", "-S", "-c", "pass"]
    for flags in (["--json", "--brief"], ["--brief", "--json"], ["--brief", "--dry-run"],
                  ["--brief", "--brief"], ["--cwd", "--brief"]):
        reject("run", *flags, *local)
    reject("submit", "--brief", *local)
    (root / "invalid.json").write_text(json.dumps([local, ["--brief", *local]]))
    reject("batch", "invalid.json")
    assert cli("list", "--brief").stdout == listing.stdout

    # No logs exist. The saved diagnostic must stay out of the brief output.
    directory = store / "jobs" / "0123456789abcdef"
    directory.mkdir(mode=0o700)

    def saved(state, exit_code, line, *, fallback=125, **fields):
        meta = dict(id=directory.name, provider="codex", state=state, exit=exit_code,
                    message="private diagnostic", **fields)
        (directory / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        brief(directory.name, line, fallback if exit_code is None else exit_code)

    saved("unknown", None, b"unknown\t-\n")
    # Cancellation before submission has no program exit to print.
    saved("cancelled", None, b"cancelled\t-\n", fallback=130)
    saved("cancelled", 130, b"cancelled\t130\n")
    saved("done", 0, b"done\t0\n", logs_pruned=True, stdout_dropped=0, stderr_dropped=0)
    saved("failed", 7, b"failed\t7\t3\t0\n", stdout_dropped=3)
    saved("done", 0, b"done\t0\t0\t9\n", stdout_dropped=0, stderr_dropped=9)
    saved("done", 0, b"done\t0\t4\t4294967297\n", stdout_dropped=4, stderr_dropped=2**32 + 1)

    for state, code in (("private_canary", None), ("unknown", 0), ("failed", 0), ("failed", 256),
                        ("done", 3), ("done", None), ("failed", -1), ("cancelled", 0),
                        ("running", 7), ("blocked", 125), ("awaiting_receipt", 1)):
        record = dict(id=directory.name, provider="ssh", state=state, exit=code,
                      created_ms=time.time_ns() // 1_000_000)
        (directory / "meta.json").write_text(json.dumps(record))
        health = json.loads(cli("health", "--json").stdout)
        assert health["providers"]["ssh"]["unknown"] == health["providers"]["ssh"]["jobs"] == 1
        assert health["reason_counts"]["invalid_metadata"] == 1
        reject("cancel", directory.name, "--json")
        assert not (directory / "cancel").exists()
        assert json.loads((directory / "meta.json").read_text()) == record
        for action in ("status", "result", "wait"):
            reject(action, directory.name, "--brief")
        for action in ("result", "wait"):
            reject(action, directory.name)
            assert json.loads(cli(action, directory.name, "--json", code=125).stdout) == record

    # Existing state directories must still pass the privacy checks.
    for parent in (store, store / "jobs"):
        parent.chmod(0o710)
        try:
            reject("status", directory.name, "--brief")
        finally:
            parent.chmod(0o700)

    # A history scan would recover this abandoned job. Replaying either
    # output stream would fail because its path is a directory.
    sibling = store / "jobs" / "fedcba9876543210"
    sibling.mkdir(mode=0o700)
    record = json.dumps(dict(id=sibling.name, provider="local", state="running",
                             exit=None, message="x" * 60000))
    (sibling / "meta.json").write_text(record)
    for stream in ("stdout", "stderr"):
        (directory / stream).mkdir(mode=0o700)
    saved("done", 0, b"done\t0\n")
    saved("failed", 23, b"failed\t23\n")
    assert (sibling / "meta.json").read_text() == record
    assert not (sibling / "worker.lock").exists()
