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

    def invoke(*args, code=0, stdin=subprocess.DEVNULL):
        source = {"input": stdin} if isinstance(stdin, bytes) else {"stdin": stdin}
        result = subprocess.run([cli, *args], cwd=root, env=env, capture_output=True,
                                timeout=15, **source)
        if result.returncode != code:
            raise AssertionError(f"Expected exit {code}, got {result!r}")
        return result.stdout, result.stderr

    def metadata(*args, stdin=subprocess.DEVNULL):
        out, err = invoke(*args, stdin=stdin)
        if err:
            raise AssertionError(f"Unexpected stderr for {args!r}: {err!r}")
        return json.loads(out)

    [local] = [row for row in metadata("doctor", "--json") if row["provider"] == "local"]
    assert local["installed"] is True and local["workspace_required"] is False, local
    out, err = invoke("run", "--provider", "local", "--", code=125)
    assert not out and err, (out, err)

    # Escape bare batch preview flags when using them as filenames.
    program = ["--", sys.executable, "-I", "-c", "pass", "--dry-run", "--json"]
    row = ["--provider", "local", *program]
    for name in ("./--dry-run", "--json", "--jobs"):
        (root / name).write_text(json.dumps([["--stdin", name, *row]]), encoding="utf-8")
        [plan] = metadata("batch", name, "--dry-run", "--json")
        assert plan["state"] == "planned" and plan["argc"] == len(program) - 1, plan
    for action in ("run", "submit"):
        out, err = invoke(action, "--stdin", "--dry-run", *row, code=125)
        assert not out and err, (out, err)
    out, err = invoke("batch", "--dry-run", code=125)
    assert not out and err, (out, err)
    assert metadata("list", "--json") == []

    script = ["--provider", "local", "--dry-run", "--json", "--script"]
    plan = metadata("run", *script, "-", "--", "two words", stdin=b'printf "%s" "$1" | cat\n')
    assert plan["script"] is True and (plan["state"], plan["argc"]) == ("planned", 1), plan
    limit = 1024 * 1024
    plan = metadata("submit", *script, "-", stdin=b"#" * limit)
    assert plan["script"] is True and plan["state"] == "planned", plan

    # "-" always reads stdin. "./-" opens the file and leaves stdin untouched.
    (root / "-").write_bytes(b"exit 0\n")
    for body in (b"", b"exit 0\r\n#\x1a\x00tail", b"#" * (limit + 1)):
        out, err = invoke("run", *script, "-", stdin=body, code=125)
        assert not out and err, (out, err)
    with (root / "-").open("rb") as source:
        plan = metadata("run", *script, "./-", stdin=source)
        assert plan["script"] is True and source.tell() == 0, plan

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

    # The reader has gone away, but the original job must still be recoverable.
    seen = {job["id"]}
    for action in (["submit"], ["submit", "--json"], ["run"], ["run", "--json"]):
        reader, writer = os.pipe()
        os.close(reader)
        with os.fdopen(writer, "wb") as sink:
            lost = subprocess.run([cli, *action, *command], cwd=root, env=env, timeout=15,
                                  stdin=subprocess.DEVNULL, stdout=sink, stderr=subprocess.PIPE)
        assert lost.returncode == 125 and b"Do not resubmit" in lost.stderr, lost
        [saved] = [row["id"] for row in metadata("list", "--json") if row["id"] not in seen]
        assert f"stratopass status {saved} --json".encode() in lost.stderr, lost
        assert invoke("wait", saved, code=23) == streams
        seen.add(saved)
