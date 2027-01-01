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

    # A fresh install must identify every missing prerequisite without launching a provider.
    original = env.get("PATH", "")
    env["PATH"] = str(root)
    for shell, marker in (("bash", b"complete -"), ("fish", b"complete -c stratopass")):
        out, err = invoke("completion", shell)
        assert marker in out and b"--one-per-account" in out and out.endswith(b"\n") and not err
    for args in ((), ("unsupported",), ("bash", "fish"), ("fish", "--json")):
        out, err = invoke("completion", *args, code=125)
        assert not out and b"completion bash|fish" in err
    assert not (root / "job state").exists()
    tools = {row["provider"]: row for row in metadata("doctor", "--json")}
    for provider in ("ssh", "codex"):
        row = tools[provider]
        assert row["supported"] and not row["installed"] and row["missing"] == ["ssh"], row
    assert tools["claude"]["missing"] == ["claude", "git"], tools
    gemini = tools["gemini"]
    assert not gemini["installed"] and gemini["supported"] == (os.name != "nt"), gemini
    assert gemini["missing"] == ([] if os.name == "nt" else ["agy", "tmux"]), gemini
    local = tools["local"]
    assert local["installed"] is True and local["workspace_required"] is False, local
    assert local["supported"] and local["missing"] == [], local
    if os.name == "nt":
        (root / "claude.exe").touch()
    else:
        (root / "claude").symlink_to(sys.executable)
        for name in ("agy", "tmux"):
            (root / name).symlink_to(sys.executable)
        [gemini] = [row for row in metadata("doctor", "--json") if row["provider"] == "gemini"]
        assert gemini["installed"] and not gemini["missing"], gemini
    [claude] = [row for row in metadata("doctor", "--json") if row["provider"] == "claude"]
    assert not claude["installed"] and claude["missing"] == ["git"], claude
    assert b"claude\tagent\tmissing\tgit" in invoke("doctor")[0].splitlines()
    env["PATH"] = original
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

    strict = "--require-complete"
    for flags in ([strict, "--json"], ["--brief", strict], [strict, "--dry-run"],
                  [strict, strict], ["--cwd", strict]):
        out, err = invoke("run", *flags, *command, code=125)
        assert not out and err
    invoke("submit", strict, *command, code=125)
    invalid = root / "invalid strict.json"
    invalid.write_text(json.dumps([row, [strict, *command]]))
    invoke("batch", invalid, "--brief", code=125)
    assert metadata("list", "--json") == []

    actual = invoke("run", *command, code=23)
    assert actual == streams, actual
    [job] = metadata("list", "--json")
    status = metadata("status", job["id"], "--json")
    assert (status["id"], status["provider"], status["state"], status["exit"]) == (
        job["id"], "local", "failed", 23), status
    replay = invoke("logs", job["id"])
    assert replay == streams, replay
    for extra in (["--tail", "1"], ["--json"], ["--brief"], [strict]):
        out, err = invoke("wait", job["id"], strict, *extra, code=125)
        assert not out and err

    stats = metadata("stats", "--json")
    overall = stats["overall"]
    assert stats["providers"] == {"local": overall}, stats
    assert overall["jobs"] == 1 and overall["states"] == {"failed": 1}, overall
    assert overall["unknown_exit"] == 0, overall

    # The reader has gone away, but the original job must still be recoverable.
    seen = {job["id"]}

    def recover(err):
        [saved] = [row["id"] for row in metadata("list", "--json") if row["id"] not in seen]
        assert f"stratopass status {saved} --json".encode() in err, err
        assert invoke("wait", saved, code=23) == streams
        seen.add(saved)

    for action in (["submit", "--dry-run"], ["run", "--dry-run", "--json"],
                   ["submit"], ["submit", "--json"], ["run"], ["run", "--json"], ["run", "--brief"],
                   ["run", strict]):
        reader, writer = os.pipe()
        os.close(reader)
        with os.fdopen(writer, "wb") as sink:
            lost = subprocess.run([cli, *action, *command], cwd=root, env=env, timeout=15,
                                  stdin=subprocess.DEVNULL, stdout=sink, stderr=subprocess.PIPE)
        if "--dry-run" in action:
            assert lost.returncode == 125 and b"cannot write job preview" in lost.stderr, lost
            assert {row["id"] for row in metadata("list", "--json")} == seen
            continue
        assert lost.returncode == 125 and b"Do not resubmit" in lost.stderr, lost
        recover(lost.stderr)

    if os.name == "posix":
        # Start with fd 1 absent. A pipe with no reader still reserves that slot.
        def closed_stdout(*args):
            p = subprocess.run([cli, *args], cwd=root, env=env, timeout=15,
                               stdin=subprocess.DEVNULL, capture_output=True, preexec_fn=lambda: os.close(1))
            assert p.returncode == 125 and not p.stdout, p
            return p.stderr

        for action in ("submit", "run"):
            recover(closed_stdout(action, *command))

        manifest = root / "no stdout.json"
        manifest.write_text(json.dumps([row, command]), encoding="utf-8")
        for options in ([], ["--brief"]):
            err = closed_stdout("batch", manifest, "--jobs", "2", *options)
            lookup = err.decode().partition("stratopass status ")[2].split()
            assert len(lookup) == 3 and lookup[-1] == "--brief", err
            assert len(set(lookup[:2]) - seen) == 2, err
            assert b"cannot write job output" in closed_stdout("status", *lookup)
            assert invoke("status", *lookup) == (b"done\t0\nfailed\t23\n", b"")
            seen.update(lookup[:2])

    # Only the delivery format changes. Both binary streams remain available.
    for code in (0, 23, 125):
        body = "import sys; assert sys.argv[1:] == ['--brief']; " + child.replace("exit(23)", f"exit({code})")
        line, err = invoke("run", "--brief", *command[:-1], body, "--brief", code=code)
        saved, state, value = line.decode("ascii").rstrip("\n").split("\t")
        assert len(saved) == 16 and state == ("failed" if code else "done") and value == str(code)
        assert not err and line == f"{saved}\t{state}\t{code}\n".encode(), (line, err)
        assert line in invoke("list", "--brief")[0].splitlines(keepends=True)
        assert invoke("result", saved, strict, code=code) == streams
        assert invoke("wait", saved, strict, code=code) == streams
        # After the separator the same flag belongs to the program.
        assert invoke("run", strict, *command[:-1], body.replace("--brief", strict),
                      strict, code=code) == streams

    # A synchronous command must find its running record before doing any work.
    inspect = """
import json, os
from pathlib import Path
jobs = (Path(os.environ["STRATO_STATE"]) / "jobs").glob("*/meta.json")
records = (json.loads(path.read_bytes()) for path in jobs)
[running] = [m for m in records if m["state"] == "running"]
assert running["provider"] == "local" and running["exit"] is None
assert running["started_ms"] >= running["created_ms"] > 0
"""
    assert invoke("run", *command[:-1], inspect) == (b"", b"")

    # A faster later row must not change the output order or the batch exit.
    manifest = root / "compact.json"
    failed = [*command[:-1], "import time; time.sleep(.1); " + child]
    manifest.write_text(json.dumps([failed, row, [*command[:-1], child.replace("exit(23)", "exit(125)")]]))
    output, err = invoke("batch", manifest, "--jobs", "2", "--brief", code=23)
    lines = output.splitlines()
    assert not err and [line[16:] for line in lines] == [b"\tfailed\t23", b"\tdone\t0", b"\tfailed\t125"]
    ids = [line[:16].decode() for line in lines]
    assert invoke("status", *ids, "--brief") == (b"failed\t23\ndone\t0\nfailed\t125\n", b"")
    assert not invoke("wait", *ids, strict, code=125)[0]
    for saved, code in ((ids[0], 23), (ids[2], 125)):
        assert invoke("result", saved, "--require-complete", code=code) == streams
