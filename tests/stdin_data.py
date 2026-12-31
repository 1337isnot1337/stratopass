"""Offline local CLI checks for explicit binary process stdin on Windows, macOS and Linux."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


cli = Path(sys.argv[1]).resolve(strict=True)
local = ["--provider", "local", "--timeout", "10"]
python = ["--", sys.executable, "-I", "-c"]
echo = "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"
copy = [*python, echo]
short = b"\0\xff\r\n\x1a\n\x80end\0"
limit = 1024 * 1024
full = bytes(range(256)) * (limit // 256)

with tempfile.TemporaryDirectory(prefix="stratopass stdin ") as tmp:
    root = Path(tmp).resolve()
    state = root / "job state"
    runtime = ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH")
    env = {key: os.environ[key] for key in runtime if key in os.environ}
    env.update(HOME=tmp, USERPROFILE=tmp, APPDATA=tmp, LOCALAPPDATA=tmp, TEMP=tmp, TMP=tmp, TMPDIR=tmp,
               PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"],
               STRATO_STATE=str(state), STRATO_CONFIG=str(root / "config.json"))

    def invoke(*args, data=b"", code=0):
        result = subprocess.run([cli, *args], cwd=root, env=env, input=data,
                                capture_output=True, timeout=15)
        assert result.returncode == code, (args, result.returncode, result.stderr[:512])
        if code:
            assert not result.stdout and result.stderr, result
            return result.stderr
        assert not result.stderr, result.stderr
        return result.stdout

    binary = root / "--input 雪 & '$HOME' %PATH%.bin"
    binary.write_bytes(short)
    (root / "-").write_bytes(b"literal dash")
    (root / "empty").touch()
    (root / "too big").write_bytes(full + b"x")
    source = root / "copy's source.py"
    shell = root / "copy data.sh"
    shell.write_bytes(b"cat\n")
    manifest = root / "batch rows.json"
    marker = root / "ran"
    touch = [*local, *python, "from pathlib import Path; Path('ran').touch()"]

    # Reject conflicting streams and oversized data before creating even a detached job.
    for action in ("run", "submit"):
        for kind in ("--script", "--python"):
            invoke(action, *local, kind, "-", "--stdin", "-", data=b"# source\n", code=125)
        invoke(action, *local, "--stdin", "-", *copy, data=full + b"x", code=125)
        invoke(action, *local, "--stdin", "too big", *copy, code=125)
    invoke("run", *local, "--stdin", "empty", "--stdin", binary.name, *copy, code=125)

    # No row may run if a later row is invalid. A literal "-" file must not mask a pipe request.
    for name in ("missing", "too big", "-"):
        manifest.write_text(json.dumps([touch, [*local, "--stdin", name, *copy]]), encoding="utf-8")
        for options in ((), ("--dry-run",)):
            err = invoke("batch", manifest, "--json", *options, data=short, code=125)
            assert b"batch entry 2" in err, err
    assert not marker.exists() and not any(state.rglob("meta.json"))

    # A read through EOF must return exactly the selected bytes, including NUL and Ctrl-Z.
    (root / "other cwd").mkdir()
    assert invoke("run", *local, *copy, data=short) == b""
    assert invoke("run", *local, "--stdin", "empty", *copy, data=short) == b""
    assert invoke("run", *local, "--stdin", "-", *copy) == b""
    assert invoke("run", *local, "--stdin", "-", *copy, data=short) == short
    assert invoke("run", *local, "--cwd", "other cwd", "--stdin", binary.name, *copy,
                  data=b"ignored") == short
    assert invoke("run", *local, "--stdin", binary.name, "--python", "-", data=echo.encode()) == short
    sh = [*local, "--script", shell.name, "--stdin", "-"]
    invoke("run", "--dry-run", *sh, data=short)
    if os.name != "nt":  # Native Windows need not have sh.exe.
        assert invoke("run", *sh, data=short) == short

    # A failed launch must leave no detached handoff or private input in history.
    private = b"detached-input-canary"
    queued = json.loads(invoke("submit", "--json", *local, "--stdin", "-", "--",
                               root / "missing.exe", data=private))
    assert private not in invoke("wait", queued["id"], code=127)
    directory = state / "jobs" / queued["id"]
    assert not (directory / "stdin").exists() and not (directory / "request").exists()
    assert private not in (directory / "meta.json").read_bytes()

    # Each stream has its own 1 MiB limit. Neither may consume the other's budget.
    source.write_bytes((echo.encode() + b"\n#").ljust(limit, b" "))
    assert invoke("run", *local, "--python", source.name, "--stdin", "-", data=full) == full
    queued = json.loads(invoke("submit", "--json", *local, "--stdin", "-", "--python", source.name,
                               data=short))
    assert invoke("wait", queued["id"]) == short

    # Write 128 KiB per stream before the full reader starts draining stdin.
    # Distinct pages and an odd final length expose repeated or skipped writes.
    pending = b"".join(bytes([i]) * 4096 for i in range(256))[:-1]
    burst = bytes(range(256)) * 512
    pump = """
import os, sys
mode = sys.argv[1]
if mode == "close":
    prefix = sys.stdin.buffer.read(8191)
    os.close(0)
burst = bytes(range(256)) * 512
for stream, data in ((sys.stdout.buffer, burst), (sys.stderr.buffer, burst[::-1])):
    stream.write(data)
    stream.flush()
if mode == "echo":
    for block in iter(lambda: sys.stdin.buffer.read(8191), b""):
        sys.stdout.buffer.write(block)
elif mode == "close":
    sys.stdout.buffer.write(prefix)
raise SystemExit(37)
"""
    for mode, echoed in (("echo", pending), ("close", pending[:8191]), ("ignore", b"")):
        queued = json.loads(invoke("submit", "--json", *local, "--stdin", "-", *python, pump, mode,
                                   data=pending))
        result = subprocess.run([cli, "wait", queued["id"], "--tail", "513"], cwd=root, env=env,
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=15)
        out, err = burst + echoed, burst[::-1]
        assert result.returncode == 37, (mode, result.returncode, result.stderr[:512])
        assert (result.stdout, result.stderr) == (out[-513:], err[-513:]), mode
        folder = state / "jobs" / queued["id"]
        assert (folder / "stdout").read_bytes() == out, mode
        assert (folder / "stderr").read_bytes() == err, mode

    # Hold the reader until after submit returns and the original file changes in place.
    binary.write_bytes(full)
    release = root / "release"
    gated = """import pathlib, sys, time
while not pathlib.Path(sys.argv[1]).exists():
    time.sleep(.01)
""" + echo
    queued = json.loads(invoke("submit", "--json", *local, "--stdin", binary.name,
                               *python, gated, release))
    try:
        binary.write_bytes(short)
    finally:
        release.touch()
    assert invoke("wait", queued["id"]) == full

    # Row one changes a later input after preflight. Execution must use the captured bytes.
    mutate = [*local, *python, "from pathlib import Path; Path('-').write_bytes(b'changed')"]
    rows = [mutate, [*local, "--stdin", "./-", *copy],
            [*local, "--python", source.name, "--stdin", binary.name]]
    manifest.write_text(json.dumps(rows), encoding="utf-8")
    _, first, second = json.loads(invoke("batch", manifest, "--json", "--jobs", "1"))
    assert (root / "-").read_bytes() == b"changed"
    assert invoke("result", first["id"]) == b"literal dash"
    assert invoke("result", second["id"]) == short
