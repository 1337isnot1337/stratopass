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
    literal = ["", "two words", "'quoted'", "$HOME", "$(touch injected)", "--dry-run", "--json"]
    record = [*local, "import json, sys; open(sys.argv[1], 'w').write(json.dumps(sys.argv[2:]))",
              str(marker), *literal]

    def batch(*options, stdin=None):
        return subprocess.run([cli, "batch", manifest, *options], env=env, cwd=root,
                              input=stdin, capture_output=True, text=True, timeout=15)

    manifest.write_text("[")
    assert batch().returncode != 0
    for invalid in [{}, [], [record, "echo"], [record, []], [record, [None]],
                    [record, ["--dry-run", *record]],
                    [record, ["--provider", "local", "--json", "--", "true"]],
                    [record, [*local, "pass\0ignored"]], [record, ["--bogus", *record]]]:
        manifest.write_text(json.dumps(invalid))
        result = batch("--json")
        assert result.returncode != 0 and not marker.exists(), result

    # Reject stdin during preflight even with valid input and a file named "-".
    (root / "-").write_text("exit 23\n")
    script_row = ["--provider", "local", "--script"]
    manifest.write_text(json.dumps([record, [*script_row, "-"]]))
    for options in [(), ("--dry-run",)]:
        result = batch("--json", *options, stdin="exit 0\n")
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

    # Row two must execute the preflight copy while seeing row one's edit on disk.
    script = root / "later 'row'.sh"
    script.write_text("""IFS= read -r changed < "$1" || exit 98
shift
printf '<%s>' "$changed" "$@"
exit 17
""")
    rewrite = [*local, "import sys; from pathlib import Path; Path(sys.argv[1]).write_text(sys.argv[2])",
               script.name, "exit 99\n"]
    args = ["--script", "missing file", *literal]
    run_script = ["--provider", "local", "--script", script.name, "--", script.name, *args]
    manifest.write_text(json.dumps([rewrite, run_script]))
    result = batch("--jobs", "1", "--json")
    assert result.returncode == 17, result
    jobs = json.loads(result.stdout)
    assert [(j["state"], j["exit"]) for j in jobs] == [("done", 0), ("failed", 17)], jobs
    logs = subprocess.run([cli, "logs", jobs[1]["id"]], cwd=root, env=env, timeout=5,
                          capture_output=True, text=True, check=True)
    assert logs.stdout == "<exit 99>" + "".join(f"<{arg}>" for arg in args), logs
    assert not logs.stderr and not (root / "injected").exists(), logs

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
    rows.insert(0, [*rows[0], "--", sys.executable, "-I", "-c", inspect, script.name])
    script.write_text('exit "$1"\n')
    manifest.write_text(json.dumps([*rows, [*script_row, script.name, "--", "17"]]))
    result = batch("--jobs", "1", "--json")
    assert result.returncode == 17, result
    assert [job["exit"] for job in json.loads(result.stdout)] == [0, 0, 0, 0, 0, 17], result
    assert script.read_text() == "exit 99" and not any(staging.iterdir())
