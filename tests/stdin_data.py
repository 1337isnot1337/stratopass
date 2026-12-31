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

    # Each stream has its own 1 MiB limit. Neither may consume the other's budget.
    source.write_bytes((echo.encode() + b"\n#").ljust(limit, b" "))
    assert invoke("run", *local, "--python", source.name, "--stdin", "-", data=full) == full
    queued = json.loads(invoke("submit", "--json", *local, "--stdin", "-", "--python", source.name,
                               data=short))
    assert invoke("wait", queued["id"]) == short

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
