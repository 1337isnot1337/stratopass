"""Replay binary log tails and complete results without running a provider."""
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

    def cli(*args, expected=0, stdout=subprocess.PIPE, stderr=subprocess.PIPE):
        result = subprocess.run([binary, *args], cwd=root, env=env, timeout=5,
                                stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr)
        assert result.returncode == expected, (args, result.returncode, (result.stderr or b"")[:160])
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

    # Append mode preserves the source until the CLI checks both output handles.
    for stream in ("stdout", "stderr"):
        for source in ("stdout", "stderr"):
            with (job / source).open("ab") as target:
                rejected = cli("logs", job_id, expected=125, **{stream: target})
            assert not rejected.stdout and err not in (rejected.stderr or b""), (stream, source)
            assert snapshot() == before, (stream, source)

    merged = root / "merged.log"
    merged.write_bytes(b"existing\n")
    with merged.open("ab") as target:
        cli("logs", job_id, stdout=target, stderr=subprocess.STDOUT)
    assert merged.read_bytes() == b"existing\n" + out + err

    for value in ("", "-1", "1x", "1048577", "4294967296"):
        rejected = cli("logs", job_id, "--tail", value, expected=125)
        assert not rejected.stdout and rejected.stderr, value
    for args in ((job_id, "--tail"), ("--tail", "1", job_id), (job_id, "1", "--tail"),
                 (job_id, "--tail", "1", "--tail", "2"),
                 (job_id, "--tail", "1", "--json"), ("--json", job_id, "--tail", "1")):
        rejected = cli("logs", *args, expected=125)
        assert not rejected.stdout and rejected.stderr, args
    assert snapshot() == before

    def strict_result(record, expected):
        (job / "meta.json").write_text(json.dumps(record))
        saved = snapshot()
        result = cli("result", job_id, "--require-complete", expected=expected)
        if expected == 125:
            assert not result.stdout and result.stderr and err not in result.stderr, record
        else:
            assert (result.stdout, result.stderr) == (out, err), record
        assert snapshot() == saved

    for invalid in (dict(exit=0.5), dict(provider="ssh", exit=-1), dict(provider="ssh", exit=256), dict(exit=True),
                    dict(exit=0), dict(state="done"), dict(provider=None), dict(provider="unsupported")):
        strict_result(dict(meta, **invalid), 125)
    strict_result(dict(meta, exit=2**63 + 7), 125)
    if os.name == "nt":
        strict_result(dict(meta, exit=256), 256)
        strict_result(dict(meta, exit=-1), 2**32 - 1)
    strict_result(dict(meta, state="cancelled", exit=130), 125)
    strict_result(dict(meta, state="failed", exit=130), 130)
    strict_result(dict(meta, provider="claude", state="cancelled", exit=None), 125)
    assert not cli("result", job_id, expected=130).stdout
    # Older plain SSH jobs saved full streams without either dropped-byte count.
    strict_result(dict(meta, provider="ssh"), 23)

    # Bounded SSH and receipt-based providers need two explicit integer zeros.
    for target in (dict(provider="ssh", capture=True), dict(provider="codex", capture=True),
                   dict(provider="codex-agent", mode="agent")):
        captured = dict(meta, tail=len(out), **target)
        strict_result(dict(captured, stdout_dropped=0, stderr_dropped=0), 23)
        for counts in (dict(stdout_dropped=0), dict(stderr_dropped=0),
                       dict(stdout_dropped=0.0, stderr_dropped=0),
                       dict(stdout_dropped=0, stderr_dropped=False)):
            strict_result(dict(captured, **counts), 125)

        # Ordinary result still returns the saved bytes when capture omitted output.
        strict_result(dict(captured, stdout_dropped=1, stderr_dropped=0), 125)
        full = cli("result", job_id, expected=23)
        assert (full.stdout, full.stderr) == (out, err), target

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
