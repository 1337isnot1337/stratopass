"""Require a complete saved result before replaying either stream."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


binary = Path(sys.argv[1]).resolve(strict=True)

with tempfile.TemporaryDirectory(prefix="stratopass complete ") as tmp:
    root = Path(tmp).resolve()
    store = root / "state"
    env = {key: os.environ[key] for key in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH") if key in os.environ}
    env.update(HOME=str(root), PATH=str(root), STRATO_STATE=str(store))

    def cli(*args, expected, stdout=subprocess.PIPE, stderr=subprocess.PIPE):
        result = subprocess.run([binary, *args], cwd=root, env=env, timeout=5,
                                stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr)
        assert result.returncode == expected, (args, result.returncode, (result.stderr or b"")[:160])
        return result

    out, err = b"output\x00\xff\n", b"diagnostic\x80\x00\n"

    def run_job(code):
        child = f"import os; os.write(1, {out!r}); os.write(2, {err!r}); raise SystemExit({code})"
        run = cli("run", "--provider", "local", "--json", "--", sys.executable, "-I", "-S", "-c",
                  child, expected=code)
        saved = json.loads(run.stdout)
        assert (saved["state"], saved["exit"]) == ("failed", code), saved
        return saved

    job = run_job(23)
    meta = store / "jobs" / job["id"] / "meta.json"

    def replay(*options, streams=(out, err), saved=job):
        result = cli("result", saved["id"], *options, expected=saved["exit"])
        assert (result.stdout, result.stderr) == streams, result

    def reject(*options):
        result = cli("result", job["id"], "--require-complete", *options, expected=125)
        assert not result.stdout and result.stderr and err not in result.stderr, result

    # Local jobs omit both counts. A receipt can record explicit zeros instead.
    replay("--require-complete")
    # Programs can deliberately return the timeout or incomplete-result status.
    for code in (124, 125):
        replay("--require-complete", saved=run_job(code))
    reject("--json")
    reject("--tail", "1")

    # Append through hard links so opening the destinations cannot truncate the evidence.
    stdout, stderr = meta.parent / "stdout", meta.parent / "stderr"
    out_link, err_link = root / "out-link", root / "err-link"
    os.link(stdout, out_link)
    os.link(stderr, err_link)

    def snapshot():
        return {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in meta.parent.iterdir()}

    before = snapshot()
    with out_link.open("ab") as to_out, err_link.open("ab") as to_err:
        for command in (("logs", job["id"]), ("wait", job["id"]), ("result", job["id"]),
                        ("logs", job["id"], "--tail", "3"), ("result", job["id"], "--require-complete")):
            for dest, diag in ((to_err, subprocess.PIPE), (subprocess.PIPE, to_out), (to_err, to_out)):
                result = cli(*command, stdout=dest, stderr=diag, expected=125)
                # Even rejection diagnostics must stay out of a saved log.
                assert not result.stdout and err[-3:] not in (result.stderr or b""), command
                assert snapshot() == before, command

    # A shared destination is fine when it is independent of both saved streams.
    merged = root / "merged"
    with merged.open("ab") as target:
        cli("result", job["id"], "--require-complete", stdout=target, stderr=subprocess.STDOUT, expected=23)
    assert merged.read_bytes() == out + err
    assert snapshot() == before
    out_link.unlink()
    err_link.unlink()

    meta.write_text(json.dumps(dict(job, stdout_dropped=0, stderr_dropped=0)))
    replay("--require-complete")

    # Missing stderr bytes must prevent even the first byte of stdout from escaping.
    for stdout_dropped, stderr_dropped in ((1, 0), (0, 1), (2**32, 2**32)):
        saved = json.dumps(dict(job, stdout_dropped=stdout_dropped, stderr_dropped=stderr_dropped))
        meta.write_text(saved)
        reject()
        assert meta.read_text() == saved
        replay()

    # An interrupted prune may leave both logs on disk despite the marker.
    meta.write_text(json.dumps(dict(job, state="done", exit=0, logs_pruned=True)))
    reject()
    meta.write_text(json.dumps(job))

    # Validate stderr before replaying the nonempty stdout, even for a FIFO.
    stderr.unlink()
    reject()
    stderr.symlink_to(stdout)
    reject()
    stderr.unlink()
    os.mkfifo(stderr)
    reject()
    stderr.unlink()

    # Empty regular files are complete and preserve the original program exit.
    stderr.touch()
    replay("--require-complete", streams=(out, b""))
    stdout.write_bytes(b"")
    replay("--require-complete", streams=(b"", b""))
