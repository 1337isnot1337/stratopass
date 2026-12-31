"""Replay binary log tails from a private job history without running a provider."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


binary = Path(sys.argv[1]).resolve(strict=True)
job_id = "0123456789abcdef"

with tempfile.TemporaryDirectory(prefix="stratopass logs ") as tmp:
    root = Path(tmp).resolve()
    store = root / "state"
    runtime = ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH")
    env = {key: os.environ[key] for key in runtime if key in os.environ}
    env.update(HOME=str(root), USERPROFILE=str(root), PATH=str(root), STRATO_STATE=str(store))

    def cli(*args, expected=0):
        result = subprocess.run([binary, *args], cwd=root, env=env, timeout=5,
                                stdin=subprocess.DEVNULL, capture_output=True)
        assert result.returncode == expected, (args, result.returncode, result.stderr[:160])
        return result

    # Inherit the CLI's private Windows ACLs on the synthetic history.
    assert json.loads(cli("list", "--json").stdout) == []
    job = store / "jobs" / job_id
    job.mkdir(mode=0o777 if os.name == "nt" else 0o700)
    (job / "worker.lock").touch()
    meta = dict(id=job_id, provider="local", mode="direct", state="failed", exit=23, tail=4096)
    (job / "meta.json").write_text(json.dumps(meta))
    out = b"prefix" + bytes(range(256)) * 256 + b"\r\n\x1a\x00\xfe"
    err = b"error\x80\x00\r\n\x1a\xff"
    (job / "stdout").write_bytes(out)
    (job / "stderr").write_bytes(err)

    def snapshot():
        return {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in job.iterdir()}

    before = snapshot()
    for n in (0, 1, 5, len(err), 65535, 65536, 65537, 1048576):
        logs = cli("logs", job_id, "--tail", str(n))
        assert logs.stdout == (out[-n:] if n else b""), n
        assert logs.stderr == (err[-n:] if n else b""), n

    # Long jobs should need one wait to get the exit code and a bounded diagnostic.
    for action in ("wait", "result"):
        for n in (0, 5, 65537):
            limited = cli(action, job_id, "--tail", str(n), expected=23)
            assert limited.stdout == (out[-n:] if n else b"")
            assert limited.stderr == (err[-n:] if n else b"")
        for extra in (["--json", "--tail", "5"], ["--tail", "1048577"], ["--tail", "-1"]):
            rejected = cli(action, job_id, *extra, expected=125)
            assert not rejected.stdout and rejected.stderr

    # logs succeeds even when the program failed. result retains its exit code.
    for action, code in (("logs", 0), ("result", 23)):
        full = cli(action, job_id, expected=code)
        assert (full.stdout, full.stderr) == (out, err), action
    info = cli("logs", job_id, "--json")
    assert json.loads(info.stdout) == meta and not info.stderr

    for value in ("", "-1", "1x", "1048577", "4294967296"):
        rejected = cli("logs", job_id, "--tail", value, expected=125)
        assert not rejected.stdout and rejected.stderr, value
    for args in ((job_id, "--tail"), ("--tail", "1", job_id), (job_id, "1", "--tail"),
                 (job_id, "--tail", "1", "--tail", "2"),
                 (job_id, "--tail", "1", "--json"), ("--json", job_id, "--tail", "1")):
        rejected = cli("logs", *args, expected=125)
        assert not rejected.stdout and rejected.stderr, args
    assert snapshot() == before

    # An interrupted prune can leave both streams on disk. Even a zero tail must fail.
    meta.update(state="done", exit=0, logs_pruned=True)
    (job / "meta.json").write_text(json.dumps(meta))
    before = snapshot()
    for value in ("0", "5"):
        pruned = cli("logs", job_id, "--tail", value, expected=125)
        assert not pruned.stdout and b"pruned" in pruned.stderr and b"\xff" not in pruned.stderr
    assert snapshot() == before

    # An empty stream must not suppress a longer tail on the other stream.
    del meta["logs_pruned"]
    (job / "meta.json").write_text(json.dumps(meta))
    (job / "stdout").write_bytes(b"")
    (job / "stderr").write_bytes(out)
    before = snapshot()
    logs = cli("logs", job_id, "--tail", "65537")
    assert not logs.stdout and logs.stderr == out[-65537:]
    assert snapshot() == before
