"""Offline smoke test for a StratoPass executable on Windows, macOS or Linux."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


if len(sys.argv) != 2:
    raise SystemExit("Usage: portable_smoke.py STRATOPASS")
cli = Path(sys.argv[1]).resolve(strict=True)

with tempfile.TemporaryDirectory(prefix="stratopass smoke ") as tmp:
    root = Path(tmp).resolve()
    runtime = ("PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH")
    env = {key: os.environ[key] for key in runtime if key in os.environ}
    env.update(HOME=str(root), USERPROFILE=str(root), APPDATA=str(root), LOCALAPPDATA=str(root),
               STRATO_STATE=str(root / "job state"), STRATO_CONFIG=str(root / "config.json"))

    def invoke(*args, code=0):
        result = subprocess.run([cli, *args], cwd=root, env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=15)
        if result.returncode != code:
            raise AssertionError(f"Expected exit {code}, got {result!r}")
        return result.stdout, result.stderr

    def metadata(*args):
        out, err = invoke(*args)
        if err:
            raise AssertionError(f"Unexpected stderr for {args!r}: {err!r}")
        return json.loads(out)

    [local] = [row for row in metadata("doctor", "--json") if row["provider"] == "local"]
    assert local["installed"] is True and local["workspace_required"] is False, local
    out, err = invoke("run", "--provider", "local", "--", code=125)
    assert not out and err, (out, err)

    # Include bare LF, CRLF, Ctrl-Z and bytes after NUL to catch text-mode I/O and truncation.
    streams = (b"out\r\n\x00after\x1a\xff\n", b"err\n\x1b[31m\x00tail\r\n\x80")
    child = (f"import sys; sys.stdout.buffer.write({streams[0]!r}); "
             f"sys.stderr.buffer.write({streams[1]!r}); sys.exit(23)")
    command = ["--provider", "local", "--", sys.executable, "-I", "-c", child]
    plan = metadata("run", "--dry-run", "--json", *command)
    assert (plan["provider"], plan["state"], plan["exit"]) == ("local", "planned", None), plan
    assert metadata("list", "--json") == []

    actual = invoke("run", *command, code=23)
    assert actual == streams, actual
    [job] = metadata("list", "--json")
    status = metadata("status", job["id"], "--json")
    assert (status["id"], status["provider"], status["state"], status["exit"]) == (
        job["id"], "local", "failed", 23), status
    replay = invoke("logs", job["id"])
    assert replay == streams, replay

    stats = metadata("stats", "--json")
    overall = stats["overall"]
    assert stats["providers"] == {"local": overall}, stats
    assert overall["jobs"] == 1 and overall["states"] == {"failed": 1}, overall
    assert overall["unknown_exit"] == 0, overall
