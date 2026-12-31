"""Exercise benchmark JSON accounting without invoking a CLI or a provider."""
from contextlib import redirect_stdout
from hashlib import sha256
from io import BytesIO, StringIO
import json
from pathlib import Path
import runpy
from subprocess import CompletedProcess
import tempfile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch


benchmark = Path(__file__).resolve().parents[1] / "benchmarks" / "verify.py"
verify = runpy.run_path(str(benchmark))
main = verify["main"]
python_case = verify["STDIN_PYTHON"]


def job(name, code=0, state=None, **metadata):
    data = dict(id=name, state=state or ("failed" if code else "done"), exit=code,
                message="private-diagnostic", **metadata)
    return CompletedProcess([], code, json.dumps(data).encode(), b"private-cli-error")


def logs(stdout=b"", stderr=b""):
    return CompletedProcess([], 0, stdout, stderr)


def report(provider, limit, responses, *, repeat=1, success=False, names=(), capture=None):
    argv = ["verify.py", "fake-stratopass", "--provider", provider, "--limit", str(limit),
            "--repeat", str(repeat)]
    if capture is not None:
        argv.extend(["--capture", str(capture)])
    for name in names:
        argv.extend(["--case", name])
    output = StringIO()
    # The first four run calls take 1, 2, 3 and 4 seconds. Log reads are untimed.
    with patch("sys.argv", argv), patch("subprocess.run", side_effect=responses) as cli, \
            patch("time.monotonic", side_effect=[0, 1, 1, 3, 3, 6, 6, 10]), redirect_stdout(output):
        status = main()
    assert status == (0 if success else 1)
    assert cli.call_count == len(responses)
    for call, response in zip(cli.call_args_list, responses):
        args = call.args[0]
        if response.stdout.startswith(b'{"id":'):
            assert args[:2] == ["fake-stratopass", "run"] and "--json" in args
            if capture is not None:
                option = "--capture" if provider in ("codex", "ssh") else "--tail"
                assert args[args.index(option) + 1] == str(capture), args
            if names == ("both-streams-2300",):
                assert args[-2:] == ["--script", "-"] and call.kwargs["input"], args
            if names == (python_case.name,):
                assert args[args.index("--provider") + 1] == "local", args
                assert args[args.index("--python"):] == python_case.args, args
                assert call.kwargs["input"] == python_case.stdin and "stdin" not in call.kwargs
            job_id = json.loads(response.stdout)["id"]
        else:
            assert args == ["fake-stratopass", "logs", job_id]
    assert "private-" not in output.getvalue()
    return json.loads(output.getvalue())


# Keep cached input separate from input totals. Explicit zeroes count as
# measurements and missing cache fields stay unknown.
result = report("codex-agent", 4, [
    job("a", usage=dict(input_tokens=100, cached_input_tokens=80, output_tokens=10)), logs(b"hello\n"),
    job("b", usage=dict(input_tokens=30, cached_input_tokens=0, output_tokens=0)), logs(),
    job("c", usage=dict(input_tokens=20, output_tokens=2)), logs(b"\0\xff\r\n", b"\x80\0"),
    job("d", 23, usage=dict(input_tokens=10, cached_input_tokens=5, output_tokens=1)),
    logs(b"before", b"error"),
], success=True)
assert result["accuracy"] == result["completed_accuracy"] == 1
assert result["passed"] == 4 and result["median_elapsed_ms"] == 2500
assert result["usage"] == {
    "status": "reported",
    "input_tokens": {"reported": 4, "total": 160},
    "cached_input_tokens": {"reported": 3, "total": 85},
    "output_tokens": {"reported": 4, "total": 13},
}

# Even an unconfirmed job can report usage. It counts as an attempt and stops
# further submissions, but contributes no completed run time.
result = report("codex-agent", 2, [
    job("a", usage=dict(input_tokens=30, cached_input_tokens=0)), logs(b"hello\n"),
    job("b", stdout_dropped=2, usage=dict(input_tokens=True, cached_input_tokens=-1,
                                        output_tokens="3", extra="private-usage")), logs(),
    job("c", state="unknown", usage=dict(input_tokens=15, cached_input_tokens=12)),
], repeat=3)
assert [result[k] for k in ("planned", "attempted", "completed", "passed")] == [6, 3, 2, 1]
assert result["accuracy"] == 1 / 3 and result["completed_accuracy"] == 0.5
assert result["median_elapsed_ms"] == 1500
assert result["results"][1]["mismatches"] == ["stdout"]
assert result["usage"]["status"] == "partial"
assert result["usage"]["input_tokens"] == {"reported": 2, "total": 45}
assert result["usage"]["cached_input_tokens"] == {"reported": 2, "total": 12}
assert result["usage"]["output_tokens"] == {"reported": 0, "total": None}

result = report("codex", 1, [job("a", 7), logs(b"private-output", b"private-error")])
assert set(result["results"][0]["mismatches"]) == {"status", "stdout", "stderr"}
assert result["usage"]["status"] == "no_model_invocation" and result["passed"] == 0
for state in ("blocked", "awaiting_receipt"):
    result = report("claude", 3, [job("a", state=state)])
    assert result["attempted"] == 1 and result["accuracy"] == 0
    assert result["median_elapsed_ms"] is None and result["completed_accuracy"] is None
    assert result["usage"]["status"] == "unavailable"

wrong_status = job("x", 0)
wrong_status.returncode = 3
result = report("ssh", 1, [wrong_status, logs(b"hello\n")])
assert result["results"][0]["mismatches"] == ["status"]

result = report("codex-agent", 3, [
    job("a"), logs(b"hello\n"),
    job("c"), logs(b"\0\xff\r\n", b"\x80\0"),
    job("d", 23), logs(b"before", b"error"),
], success=True, names=("ascii", "binary", "nonzero"))
assert [row["case"] for row in result["results"]] == ["ascii", "binary", "nonzero"]

# Use the probe's own payload and expected streams. Only mock the CLI boundary.
assert isinstance(python_case.stdin, bytes) and python_case.stdin
assert python_case.args[:3] == ["--python", "-", "--"] and python_case.args[3:]
result = report("local", 1, [job("py", python_case.code), logs(python_case.stdout, python_case.stderr)],
                success=True, names=("stdin-python",))
[row] = result["results"]
assert row["case"] == "stdin-python" and row["exit"] == python_case.code and not row["mismatches"], row

# Resolve a named provider offline. Never print the alias or choose a fallback.
output = StringIO()
with patch("sys.argv", ["verify.py", "fake", "--account", "private-alias", "--limit", "1"]), \
     patch("subprocess.run", side_effect=[CompletedProcess([], 0, b'{"provider":"codex-agent"}'),
                                          job("a", account="private-alias", provider="codex-agent"), logs(b"hello\n")]) as cli, redirect_stdout(output):
    assert main() == 0
    assert "--dry-run" in cli.call_args_list[0].args[0]
    command = cli.call_args_list[1].args[0]
    assert "--provider" not in command and command[command.index("--account")+1] == "private-alias"
    assert "private-alias" not in output.getvalue()
    assert json.loads(output.getvalue())["provider"] == "codex-agent"

# Stop if a registry change would attribute an agent turn to a direct adapter.
output = StringIO()
with patch("sys.argv", ["verify.py", "fake", "--account", "private-alias", "--limit", "2"]), \
     patch("subprocess.run", side_effect=[CompletedProcess([], 0, b'{"provider":"ssh"}'),
                                          job("b", account="private-alias", provider="codex-agent")]) as cli, redirect_stdout(output):
    assert main() == 1 and cli.call_count == 2
    assert "private-alias" not in output.getvalue()
    result = json.loads(output.getvalue())
    assert result["passed"] == 0 and result["usage"]["status"] == "unavailable"
    assert result["results"][0]["state"] == "target_changed"

# The CLI exit, exact binary suffix and exact number of omitted bytes all matter.
for provider in ("ssh", "codex", "codex-agent", "gemini"):
    bounded = report(provider, 1, [
        job("e", stdout_dropped=3, stderr_dropped=1), logs(b"\n", b"\0"),
    ], names=("binary",), capture=1, success=True)
    assert bounded["capture_bytes_per_stream"] == 1 and bounded["passed"] == 1
zero = report("codex-agent", 1, [
    job("f", 23, stdout_dropped=6, stderr_dropped=5), logs(),
], names=("nonzero",), capture=0, success=True)
assert zero["passed"] == 1
for wrong in (True, None, 0, 2):
    bad = report("ssh", 1, [
        job("g", stdout_dropped=3, stderr_dropped=wrong), logs(b"\n", b"\0"),
    ], names=("binary",), capture=1)
    assert bad["results"][0]["mismatches"] == ["stderr"]


# Run the generated probe in memory. A flipped first byte is outside both
# retained suffixes, so only the probe's exit can expose the corruption.
def check_binary_stdin(limit, *, corrupt=False, wrong_count=None):
    payload = bytes(range(256)) + b"\r\n\0"
    literal = ["-c", "", "two words", "it's $HOME", r"\*", "--stdin", "-"]
    out, err = BytesIO(), BytesIO()

    def fake(args, **kwargs):
        if args[1] == "logs":
            assert args == ["fake", "logs", "bin"]
            return logs(out.getvalue()[-limit:], err.getvalue()[-limit:]) if limit else logs()
        assert args[:2] == ["fake", "run"] and args[args.index("--tail") + 1] == str(limit)
        index = args.index("--python") + 1
        script, *options = args[index:]
        assert options == ["--stdin", "-", "--", *literal]
        assert kwargs["input"] == payload and "stdin" not in kwargs
        data = b"\x01" + payload[1:] if corrupt else payload
        with patch.multiple("sys", argv=[script, *literal], stdin=SimpleNamespace(buffer=BytesIO(data)),
                            stdout=SimpleNamespace(buffer=out), stderr=SimpleNamespace(buffer=err)), \
                TestCase().assertRaises(SystemExit) as stopped:
            runpy.run_path(script)
        assert stopped.exception.code == (99 if corrupt else 37)
        assert out.getvalue() == data and err.getvalue() == b"\0".join(arg.encode() for arg in literal)
        counts = dict(stdout_dropped=259 - limit, stderr_dropped=37 - limit)
        if wrong_count:
            counts[wrong_count + "_dropped"] += 1
        return job("bin", stopped.exception.code, **counts)

    argv = ["verify.py", "fake", "--provider", "codex-agent", "--case", "binary-stdin", "--capture", str(limit)]
    output = StringIO()
    with patch("sys.argv", argv), patch("subprocess.run", side_effect=fake) as cli, redirect_stdout(output):
        status = main()
    assert [call.args[0][1] for call in cli.call_args_list] == ["run", "logs"]
    result = json.loads(output.getvalue())
    [row] = result["results"]
    expected = ["status"] if corrupt else [wrong_count] if wrong_count else []
    assert row["case"] == "binary-stdin" and row["mismatches"] == expected, row
    assert result["planned"] == result["attempted"] == 1 and result["capture_bytes_per_stream"] == limit
    assert status == (1 if expected else 0)


for limit in (0, 8):
    check_binary_stdin(limit)
    for stream in ("stdout", "stderr"):
        check_binary_stdin(limit, wrong_count=stream)
check_binary_stdin(0, corrupt=True)


def check_both_streams(streams, counts, mismatches, *, cli_exit=23, saved_exit=23):
    launch = job("h", saved_exit, **counts)
    launch.returncode = cli_exit
    result = report("gemini", 1, [launch, logs(**streams)],
                    names=("both-streams-2300",), capture=2300, success=not mismatches)
    [row] = result["results"]
    assert result["capture_bytes_per_stream"] == 2300
    assert row["case"] == "both-streams-2300" and row["exit"] == saved_exit, row
    assert row["mismatches"] == mismatches, row


# Equal retained lengths hide different original lengths and opposite byte orders.
binary = bytes(range(256))
tails = dict(stdout=(binary * 12)[-2300:], stderr=(binary[::-1] * 10)[-2300:])
drops = dict(stdout_dropped=772, stderr_dropped=260)
check_both_streams(tails, drops, [])
# Keep the failed state, exact tails and dropped counts fixed while varying each exit.
check_both_streams(tails, drops, ["status"], cli_exit=0)
check_both_streams(tails, drops, ["status"], saved_exit=17)
for stream, data in tails.items():
    corrupt = bytearray(data)
    corrupt[len(data) // 2] ^= 1
    check_both_streams({**tails, stream: bytes(corrupt)}, drops, [stream])

    key = stream + "_dropped"
    missing = drops.copy()
    count = missing.pop(key)
    check_both_streams(tails, missing, [stream])
    for wrong in (count + 1, -1, None, True, str(count), float(count)):
        check_both_streams(tails, {**drops, key: wrong}, [stream])


# Exercise the paired SSH benchmark without spawning a CLI or generating 10 MiB.
def check_paired_captures():
    fixture = runpy.run_path(str(benchmark.with_name("bounded.py")))
    check_logs, compare = fixture["check_logs"], fixture["compare"]
    error = fixture["BenchmarkError"]
    checks = TestCase()
    hashes = {}
    with tempfile.TemporaryDirectory() as tmp:
        state = Path(tmp)
        folder = state / "jobs" / "0123456789abcdef"
        folder.mkdir(parents=True)
        for limit in (0, 512, 8192):
            row = dict(id=folder.name, stdout_dropped=8 * 1024**2 - limit,
                       stderr_dropped=2 * 1024**2 - limit)
            # Last 64 KiB blocks have different markers but identical final 256 bytes.
            tails = {}
            for name, marker in (("stdout", 127), ("stderr", 159)):
                block = bytes([marker]) * 65280 + bytes(range(256))
                tails[name] = block[65536 - limit:]
                (folder / name).write_bytes(tails[name])
            hashes[limit] = {key: sha256(data).hexdigest() for key, data in tails.items()}
            assert check_logs(state, row, limit) == (2 * limit, hashes[limit])

            for name, data in tails.items():
                key = name + "_dropped"
                for wrong in (row[key] + 1, float(row[key])):
                    with checks.assertRaisesRegex(error, key):
                        check_logs(state, {**row, key: wrong}, limit)
                path = folder / name
                path.write_bytes(data + b"x")
                with checks.assertRaisesRegex(error, name):
                    check_logs(state, row, limit)
                if limit:
                    path.write_bytes(b"x" + data[1:])
                    with checks.assertRaisesRegex(error, name):
                        check_logs(state, row, limit)
                path.write_bytes(data)

    # A candidate can be internally consistent and still disagree with the baseline.
    def paired(mismatch=False):
        def sample(binary, limit):
            digest = hashes[limit].copy()
            if mismatch and binary == "private-new" and limit == 8192:
                digest["stderr"] = digest["stdout"]
            return 2, 1, 64, {"log_bytes": 2 * limit}, digest

        with patch.dict(compare.__globals__, sample=sample):
            return compare("private-old", "private-new", paired=True)

    summary = paired()
    assert "private-" not in json.dumps(summary)
    for limit, expected in hashes.items():
        for role in ("baseline", "candidate"):
            row = summary[f"{role}_capture_{limit}"]
            assert row["log_bytes"] == 2 * limit and row["log_sha256"] == expected
    with checks.assertRaisesRegex(error, "candidate_capture_8192 retained different output"):
        paired(mismatch=True)


check_paired_captures()
