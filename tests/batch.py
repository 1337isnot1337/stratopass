"""Offline checks for batch preflight, argument handling and scheduling."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


cli = Path(sys.argv[1]).resolve()
local = ["--provider", "local", "--", sys.executable, "-c"]

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    env = dict(os.environ, HOME=tmp, STRATO_STATE=str(root / "state"))
    manifest = root / "jobs with spaces.json"
    marker = root / "ran"
    literal = ["", "two words", "'quoted'", "$HOME", "$(touch injected)", "--dry-run", "--json",
               "--one-per-account", "--brief", "--account", "literal"]
    record = [*local, "import json, sys; open(sys.argv[1], 'w').write(json.dumps(sys.argv[2:]))",
              str(marker), *literal]

    def batch(*options, stdin=None, env=env):
        return subprocess.run([cli, "batch", manifest, *options], env=env, cwd=root,
                              input=stdin, capture_output=True, text=True, timeout=15)

    manifest.write_text(json.dumps([record, [*local, "pass"]]))
    preview = batch("--check", "--one-per-account")
    assert preview.returncode == 0 and preview.stdout == "planned\t2\n" and not marker.exists()
    assert batch("--one-per-account", "--jobs", "2").returncode == 0
    assert json.loads(marker.read_text()) == literal
    marker.unlink()

    for flags in (["--brief", "--brief"], ["--check", "--brief"], ["--brief", "--check"],
                  ["--dry-run", "--brief"], ["--brief", "--dry-run"], ["--brief", "--json"],
                  ["--json", "--brief"]):
        bad = batch(*flags)
        assert bad.returncode == 125 and not bad.stdout and bad.stderr and not marker.exists(), bad

    result = batch("--brief", "--jobs", "2", "--one-per-account")
    assert result.returncode == 0 and not result.stderr and json.loads(marker.read_text()) == literal, result
    assert [line[16:] for line in result.stdout.splitlines()] == ["\tdone\t0"] * 2
    marker.unlink()

    manifest.write_text("[")
    assert batch().returncode != 0
    for invalid in [{}, [], [record, "echo"], [record, []], [record, [None]],
                    [record, ["--dry-run", *record]], [record, ["--brief", *record]],
                    [record, ["--provider", "local", "--json", "--", "true"]],
                    [record, [*local, "pass\0ignored"]], [record, ["--bogus", *record]]]:
        manifest.write_text(json.dumps(invalid))
        result = batch("--json")
        assert result.returncode != 0 and not marker.exists(), result

    # Reject stdin and mixed interpreters before any row runs, even with a file named "-".
    (root / "-").write_text("exit 23\n")
    script_row = ["--provider", "local", "--script"]
    python_row = ["--provider", "local", "--python"]
    for row in ([*script_row, "-"], [*python_row, "-"],
                [*script_row, "./-", "--python", "./-"], [*python_row, "./-", "--script", "./-"]):
        manifest.write_text(json.dumps([record, row]))
        for options in [(), ("--dry-run",)]:
            result = batch("--json", *options, stdin="':'\n")
            assert result.returncode == 125 and "batch entry 2" in result.stderr, result
            assert not marker.exists(), result

    # Every provider must enforce its limit even on a shared, already validated script.
    source = root / "oversize.sh"
    source.write_bytes(b"#" * (96 * 1024 + 1))
    dock = ["--provider", "dock", "-w", "build", "--script", source.name]
    manifest.write_text(json.dumps([record, [*script_row, source.name], dock]))
    for options in [(), ("--dry-run",)]:
        result = batch("--json", *options)
        assert result.returncode == 125 and "batch entry 3" in result.stderr, result
        assert not marker.exists(), result

    # SSH accepts raw bytes. Only the valid snapshot can reuse its Codex UTF-8 check.
    raw, valid = root / "raw", root / "valid"
    raw.write_bytes(b"#\xc3\xff\n")
    valid.write_bytes(b"#\xc3\xa9\n")
    ssh = ["--provider", "ssh", "-w", "build", "--script", raw.name]
    agent = ["--provider", "codex-agent"]
    accepted = [record, ssh, [*agent, "--script", valid.name],
                [*agent, "--python", valid.name, "--", "café", ""]]
    manifest.write_text(json.dumps(accepted))
    result = batch("--json", "--dry-run", env=dict(env, PATH=tmp))
    assert result.returncode == 0 and not marker.exists(), result
    plans = json.loads(result.stdout)
    assert [(p.get("python_script", False), p["argc"]) for p in plans[2:]] == [(False, 0), (True, 2)], plans

    def reject_raw_after(rows):
        manifest.write_text(json.dumps([*rows, [*agent, "--python", raw.name]]))
        for options in [(), ("--dry-run",)]:
            result = batch("--json", *options, env=dict(env, PATH=tmp))
            assert result.returncode == 125 and f"batch entry {len(rows) + 1}:" in result.stderr, result
            assert "UTF-8" in result.stderr, result

    reject_raw_after(accepted)
    assert not marker.exists()

    manifest.write_text(json.dumps([[*script_row, "./-"]]))
    assert batch("--dry-run").returncode == 0
    result = batch("--json", stdin="exit 0\n")
    assert result.returncode == 23 and json.loads(result.stdout)[0]["exit"] == 23, result

    manifest.write_text(json.dumps([record] * 257))
    assert batch("--dry-run").returncode != 0

    # Use valid JSON with trailing whitespace to isolate the byte limit.
    at_limit = json.dumps([record]).encode().ljust(1024 * 1024)
    manifest.write_bytes(at_limit + b" ")
    assert batch("--dry-run").returncode != 0

    manifest.write_text(json.dumps([record]))
    for options in [("--jobs",), ("--jobs", "0"), ("--jobs", "11"), ("--jobs", "-1"),
                    ("--jobs", "2x"), ("--jobs", "2", "--jobs", "3"), ("--unknown",)]:
        result = batch(*options)
        assert result.returncode != 0 and not marker.exists(), result

    manifest.write_bytes(at_limit)
    result = batch("--dry-run", "--jobs", "10", "--json")
    assert result.returncode == 0 and not marker.exists(), result
    [plan] = json.loads(result.stdout)
    assert plan["provider"] == "local", plan

    # The first job waits for the second, so a serial default would fail.
    wait = """import sys, time
from pathlib import Path
for _ in range(500):
    if Path(sys.argv[1]).exists():
        sys.exit(7)
    time.sleep(.01)
sys.exit(99)
"""
    manifest.write_text(json.dumps([[*local, wait, str(marker)], record,
                                    [*local, "raise SystemExit(13)"]]))
    result = batch("--json")
    assert result.returncode == 7, result
    jobs = json.loads(result.stdout)
    assert [job["state"] for job in jobs] == ["failed", "done", "failed"], jobs
    assert [job["exit"] for job in jobs] == [7, 0, 13], jobs
    assert json.loads(marker.read_text()) == literal and not (root / "injected").exists()

    trace = root / "trace"
    log = """import sys, time
with open(sys.argv[1], 'a') as f:
    print('start', sys.argv[2], file=f, flush=True)
    time.sleep(.1)
    print('end', sys.argv[2], file=f)
"""
    manifest.write_text(json.dumps([[*local, log, str(trace), i] for i in ("a", "b")]))
    result = batch("--jobs", "1")
    assert result.returncode == 0, result
    assert trace.read_text().splitlines() == ["start a", "end a", "start b", "end b"]

    # Both interpreters must use the same preflight copy after row one edits the file.
    # The shell sees a colon command and exits inside Python's opening docstring.
    script = root / "later 'row'.sh"
    script.write_text("""''':'
IFS= read -r changed < "$1" || exit 98
shift
printf '<%s>' "$changed" "$@"
exit 17
':'''
import json, sys
print(json.dumps(sys.argv[1:]))
""")
    rewrite = [*local, "import sys; from pathlib import Path; Path(sys.argv[1]).write_text(sys.argv[2])",
               script.name, "exit 99\n"]
    args = ["--script", "missing file", "--python", *literal]
    run_script = [*script_row, script.name, "--", script.name, *args]
    run_python = [*python_row, script.name, "--", *args]
    manifest.write_text(json.dumps([rewrite, run_script, run_python]))
    result = batch("--jobs", "1", "--json")
    assert result.returncode == 17, result
    jobs = json.loads(result.stdout)
    assert [(j["state"], j["exit"]) for j in jobs] == [("done", 0), ("failed", 17), ("done", 0)], jobs
    assert not jobs[1].get("python_script") and jobs[2]["python_script"] is True, jobs
    logs = subprocess.run([cli, "logs", jobs[1]["id"]], cwd=root, env=env, timeout=5,
                          capture_output=True, text=True, check=True)
    assert logs.stdout == "<exit 99>" + "".join(f"<{arg}>" for arg in args), logs
    assert not logs.stderr and not (root / "injected").exists(), logs
    python_logs = subprocess.check_output([cli, "logs", jobs[2]["id"]], cwd=root, env=env, timeout=5)
    assert json.loads(python_logs) == args

    # The first invocation replaces both sources. Reuse the original bytes with new arguments.
    empty = root / "empty.sh"
    empty.touch()
    script.write_text("""echo 'exit 98' > "$1"
echo 'exit 99' > "$2"
exit "$3"
""")
    same = [*script_row, script.name, "--", script.name, empty.name]
    manifest.write_text(json.dumps([[*same, "0"], [*same, "7"], [*script_row, empty.name]]))
    result = batch("--jobs", "1", "--json")
    assert result.returncode == 7, result
    assert [job["exit"] for job in json.loads(result.stdout)] == [0, 7, 0], result
    assert script.read_text() == "exit 98\n" and empty.read_text() == "exit 99\n"

    # Four unique 1 MiB scripts fit even when the first runs twice. Only the fifth spills.
    staging = root / "staging"
    staging.mkdir()
    env["TMPDIR"] = str(staging)
    inspect = """import os, sys
from pathlib import Path
[folder] = Path(os.environ["TMPDIR"]).iterdir()
[copy] = folder.iterdir()
assert (folder.stat().st_mode | copy.stat().st_mode) & 0o077 == 0
source = Path(sys.argv[1])
assert copy.read_bytes() == source.read_bytes()
source.write_text("exit 99")
"""
    rows = []
    for i in range(4):
        large = root / f"large-{i}.sh"
        body = f'[ "$#" -eq 0 ] || exec "$@"\nexit 0\n#{i}'
        large.write_bytes(body.encode().ljust(1024 * 1024))
        rows.append([*script_row, large.name])
    # Spilling the fifth script would replace its ambiguous name before parsing.
    for flag in ("--dry-run", "--check"):
        (root / flag).write_text("exit 0\n")
        manifest.write_text(json.dumps([*rows, [*script_row, flag]]))
        result = batch("--jobs", "1")
        assert result.returncode == 125 and "batch entry 5" in result.stderr, result
        assert not result.stdout and not any(staging.iterdir())

    rows.insert(0, [*rows[0], "--", sys.executable, "-I", "-c", inspect, script.name])
    script.write_text('exit "$1"\n')
    manifest.write_text(json.dumps([*rows, [*script_row, script.name, "--", "17"]]))
    result = batch("--jobs", "1", "--json")
    assert result.returncode == 17, result
    assert [job["exit"] for job in json.loads(result.stdout)] == [0, 0, 0, 0, 0, 17], result
    assert script.read_text() == "exit 99" and not any(staging.iterdir())

    # Beyond the cache limit, a valid snapshot can expire before the invalid one is read.
    reject_raw_after([*rows, *accepted])
    assert not any(staging.iterdir())
