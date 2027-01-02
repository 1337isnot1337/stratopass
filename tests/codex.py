"""Exercise the Codex CLI adapter offline using the actual Python job packet."""
from base64 import b64encode
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile


cli = Path(sys.argv[1]).resolve()
thread = "019abcde-1234-7123-8123-123456789abc"
fake = r'''#!/usr/bin/env python3
from base64 import b64decode
from hashlib import sha256
import json, os, subprocess, sys
from pathlib import Path

root = Path(__file__).resolve().parent
with (root / "calls").open("a") as calls:
    print(Path.cwd(), file=calls)
mode = os.environ["MODE"]
argv = sys.argv[1:]
if mode in ("environment", "account", "no-ack"):
    i = argv.index("--env")
    assert i + 2 < len(argv) and argv[i + 1] == os.environ["EXPECTED_ENV_ID"]
    del argv[i:i + 2]
assert argv == ["exec", "--cloud", "--json", "--effort", "low", "--skip-git-repo-check", "-"]
# The adapter canonicalizes the workspace even when /tmp is a symlink.
cwd = Path.cwd()
assert not any(cwd.iterdir()) and Path(os.environ["PWD"]) == cwd
assert Path(os.environ["GIT_CEILING_DIRECTORIES"]) == cwd.parent
assert not {"GIT_DIR", "GIT_WORK_TREE", "OLDPWD", "OPENAI_API_KEY", "CODEX_API_KEY",
            "OPENAI_BASE_URL", "CODEX_THREAD_ID"}.intersection(os.environ)

prompt = sys.stdin.read()
assert "caller-private" not in prompt and str(root) not in prompt and os.environ["HOME"] not in prompt
if mode in ("stdin", "python"):
    # Inspect the active job before the CLI can remove a staged script.
    [job] = (root / "state" / "jobs").iterdir()
    assert not (job / "script").exists()
    assert not any(b"private-script" in p.read_bytes() for p in job.rglob("*") if p.is_file())
_, marker, packet = prompt.partition("python3 -I - <<'PY'\n")
packet, end, rest = packet.partition("\nPY\n")
assert marker and end and not rest
receipt = subprocess.check_output([sys.executable, "-I", "-"], input=packet,
                                  text=True, timeout=5)
(root / "packet.json").write_text(receipt)

def legacy_receipt():
    # The old per-stream digests remain valid when a competing answer changes exit.
    row = json.loads(receipt)
    old = dict(job=row["job"], exit=row["exit"])
    for key, name in (("o", "stdout"), ("e", "stderr")):
        old[name] = row[key]
        old[name + "_dropped"] = row[key + "d"]
        old[name + "_sha256"] = sha256(b64decode(row[key], validate=True)).hexdigest()
    return old

def event(kind, **fields):
    print(json.dumps(dict(type=kind, **fields)))

print("private-diagnostic", file=sys.stderr)
if mode == "noisy-stderr":
    sys.stderr.buffer.write(b"x" * (8 * 1024 * 1024 + 1))
if mode == "no-ack":
    sys.exit(0)  # The command ran, but no acknowledgement reached the client.
if mode != "no-thread":
    event("thread.started", thread_id=os.environ["THREAD"])
if mode != "no-start":
    event("turn.started")
if mode == "tool-turn":
    event("item.completed", item=dict(type="command_execution", aggregated_output="private-event"))
    event("turn.completed", usage=dict(input_tokens=101, cached_input_tokens=11, output_tokens=3))
    event("turn.started")
if mode == "declined-earlier-turn":
    event("item.completed", item=dict(type="agent_message", phase="final_answer",
                                      text=json.dumps(dict(error="private-reason", executed=False))))
    event("turn.completed", usage=dict(input_tokens=11, output_tokens=5))
    event("turn.started")
if mode in ("big-tool", "bad-tool", "late-conflict"):
    # Write in small pieces with type last. A tool transcript cannot supply the answer.
    sys.stdout.write('{"item":{"aggregated_output":"private-event')
    for _ in range(144):
        sys.stdout.write("x" * 65536)
    if mode == "bad-tool":
        sys.stdout.write(r'\q')
    print('","type":"command_execution"},"type":"item.completed"}', flush=True)
    [job] = (root / "state" / "jobs").iterdir()
    assert json.loads((job / "meta.json").read_bytes())["remote_id"] == os.environ["THREAD"]
event("item.completed", item=dict(type="command_execution", aggregated_output=receipt))
# Last-key-wins parsing or treating NUL as EOF would hide a failure.
if mode == "duplicate-event":
    print(r'{"type":"turn.failed","\u0074ype":"item.completed","item":{"type":"other"}}')
if mode == "duplicate-item":
    print(r'{"type":"item.completed","item":{"type":"agent_message","type":"other","text":"private-event"}}')
if mode == "raw-nul":
    print('{"type":"other"}\0private-event')
if mode == "too-deep":
    print('{"type":"other","data":' + '[' * 32 + '0' + ']' * 32 + '}')
if mode in ("malformed", "invalid-kind"):
    print('{"private-event":' if mode == "malformed" else '{"type":42,"message":"private-event"}')
    sys.exit(0)
text = receipt
if mode == "fenced":
    text = chr(96)*3 + "json\n" + text + chr(96)*3
elif mode == "ambiguous":
    text += json.dumps(dict(legacy_receipt(), exit=98))
elif mode == "duplicate-job":
    # Last-key-wins parsing alone would leave a valid receipt.
    text = r'{"\u006aob":"other",' + receipt[1:]
elif mode == "padded-receipt":
    text = receipt.ljust(4 * 1024 * 1024 + 1)
if mode == "no-receipt":
    text = "private-event"
elif mode == "partial":
    text = receipt.rstrip()[:-1]
elif mode == "wrong-job":
    text = json.dumps(dict(json.loads(receipt), job="d00df00dcafef00d"))
elif mode in ("declined", "declined-first", "declined-last"):
    text = json.dumps(dict(error="private-reason", executed=False))
    if mode == "declined-first":
        text += "\n" + receipt
    elif mode == "declined-last":
        text = receipt + "\n" + text
elif mode in ("declined-fenced", "declined-fenced-trailing"):
    text = '```json\n{"error":"private-reason","executed":false}\n```'
    if mode == "declined-fenced-trailing":
        text += "\nprivate-event"
elif mode == "declined-escape":
    text = r'{"\u0065xecuted":false,"error":"private-reason"}' + "\n" + receipt
elif mode == "declined-extra":
    text = json.dumps(dict(error="private-reason", executed=False, other=[1]))
elif mode == "declined-duplicate":
    text = '{"executed":true,"error":"private-reason","executed":false}'
elif mode == "two-answers":
    event("item.completed", item=dict(type="agent_message", phase="final_answer",
                                      text=json.dumps(dict(error="private-reason", executed=False))))
elif mode == "corrupt":
    text = json.dumps(dict(legacy_receipt(), stdout_sha256="0" * 64))
elif mode == "tampered-exit":
    text = json.dumps(dict(json.loads(receipt), exit=98))
elif mode == "legacy-receipt":
    text = json.dumps(legacy_receipt())
item = dict(type="agent_message", text=text)
if mode not in ("legacy", "wrong-job"):
    item["phase"] = "commentary" if mode == "commentary-only" else "final_answer"
event("item.completed", item=item)
if mode == "backfill":
    # A late commentary message contains a valid receipt with a different exit.
    other = json.dumps(dict(legacy_receipt(), exit=73))
    event("item.completed", item=dict(type="agent_message", phase="commentary", text=other))
if mode == "failed-turn":
    event("turn.failed", error=dict(message="private-event"))
elif mode != "incomplete":
    usage = dict(input_tokens=37, cached_input_tokens=11, cache_write_input_tokens=0,
                 output_tokens=5, reasoning_output_tokens=2, total_tokens=42,
                 extra=99, detail="private-event")
    if mode == "legacy":
        usage.update(cached_input_tokens=-1, cache_write_input_tokens=True,
                     reasoning_output_tokens=1.5, total_tokens="42")
    elif mode == "zero-usage":
        usage = dict(input_tokens=0, cached_input_tokens=0, output_tokens=0, extra=99)
    event("turn.completed", usage=usage)
    if mode == "duplicate-completion":
        event("turn.completed", usage=usage)
if mode == "cut-event":
    # A clipped line must not be reported as malformed provider output.
    sys.stdout.write('{"private-event":"' + "x" * (8 * 1024 * 1024) + '"}\n')
if mode == "oversize-stdout":
    # Blank padding still counts against the ordinary event limit.
    sys.stdout.write(" " * (8 * 1024 * 1024))
if mode == "late-conflict":
    event("error", message="private-event")
if mode == "transport-error":
    sys.exit(9)
'''


def compact_receipt(job, code, stdout, stderr, od=0, ed=0):
    row = dict(job=job, exit=code, o=b64encode(stdout).decode("ascii"), od=od,
               e=b64encode(stderr).decode("ascii"), ed=ed)
    payload = "\n".join(str(row[key]) for key in ("job", "exit", "o", "od", "e", "ed"))
    row["h"] = b64encode(sha256(payload.encode("ascii")).digest()).decode("ascii")
    return row


def check(mode, args, state, code, *, script=None, stdin_script=None, stdout=b"", stderr=b"", tail=None):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        store = root / "state"
        account = mode in ("account", "no-ack")
        # For accounts, only the explicit --bin exists. PATH has no default codex.
        tool = root / ("custom codex" if account else "codex")
        tool.write_text("private-diagnostic\n" if mode == "launch-failed" else fake)
        tool.chmod(0o700)
        (root / "python3").symlink_to(sys.executable)
        (root / "private").write_text("caller-private")
        # No system PATH fallback can launch an installed provider.
        env = dict(HOME=tmp, PATH=tmp, STRATO_STATE=str(store),
                   MODE=mode, THREAD=thread, GIT_DIR=tmp + "/.git", GIT_WORK_TREE=tmp, OLDPWD=tmp,
                   OPENAI_API_KEY="dummy", CODEX_API_KEY="dummy", OPENAI_BASE_URL="dummy",
                   CODEX_THREAD_ID="dummy")
        options = []
        if stdin_script is not None:
            options = ["--python" if mode == "python" else "--script", "-"]
        elif script is not None:
            (root / "my script").write_text(script)
            options = ["--script", "my script"]

        def run(*argv, data=None):
            return subprocess.run([cli, *argv], env=env, cwd=root, capture_output=True,
                                  input=data, stdin=subprocess.DEVNULL if data is None else None,
                                  timeout=10)

        od = ed = 0
        if tail is not None:
            options.extend(["--tail", str(tail)])
            od, ed = max(0, len(stdout) - tail), max(0, len(stderr) - tail)
            stdout, stderr = stdout[od:], stderr[ed:]
        if mode == "wrong-job":
            options.append("--json")
        if mode == "timeout":
            options.extend(["--timeout","1"])
        if mode == "environment":
            (root / "non-utf8").write_bytes(b"private-script\xff")
            invalid_text = run("run", "--provider", "codex-agent", "--script", "non-utf8")
            assert invalid_text.returncode and b"UTF-8" in invalid_text.stderr
            assert b"private-script" not in invalid_text.stderr and not (root / "calls").exists()
            invalid = run("run", "--provider", "codex-agent", "--env", "--model", "--", *args)
            assert invalid.returncode == 125 and not (root / "calls").exists(), invalid
            invalid = run("run", "--provider", "codex-agent", "--env", "~env", "--", *args)
            assert invalid.returncode == 125 and not (root / "calls").exists(), invalid
            env["EXPECTED_ENV_ID"] = "0123abcd-0123-4567-89ab-0123456789ab~asenvcfg_0123456789abcdef"
            options.extend(["--env", env["EXPECTED_ENV_ID"]])

        if account:
            env["STRATO_ACCOUNTS"] = str(root / "accounts.json")
            env["EXPECTED_ENV_ID"] = "env_123456789abcdef0123456789abcdef0"
            added = run("accounts", "add", "builder", "--provider", "codex-agent",
                        "--bin", tool, "--env", env["EXPECTED_ENV_ID"])
            assert added.returncode == 0 and not (root / "calls").exists(), added
            submitted = run("submit", "--account", "builder", "--json", *options, "--", *args,
                            data=stdin_script)
            assert submitted.returncode == 0, submitted
            job_id = json.loads(submitted.stdout)["id"]
            for _ in range(2):
                result = run("wait", job_id, "--json")
                assert result.returncode == (125 if state == "unknown" else code), result
                waited = json.loads(result.stdout)
                assert (waited["id"], waited["account"], waited["provider"], waited["state"]) == (
                    job_id, "builder", "codex-agent", state), waited
                assert waited["exit"] == (None if state == "unknown" else code), waited
                assert len((root / "calls").read_text().splitlines()) == 1
        else:
            result = run("run", "--provider", "codex-agent", *options, "--", *args, data=stdin_script)
        if stdin_script is not None:
            if not account:
                assert (result.stdout, result.stderr) == (stdout, stderr), result
            assert not list(store.rglob("script"))
        listing = run("list", "--json")
        assert listing.returncode == 0, listing
        [job] = json.loads(listing.stdout)
        if mode == "launch-failed":
            assert result.returncode == 125 and job["state"] == "blocked" and job["exit"] is None, job
            assert job["message"] == "Could not start the Codex CLI" and "remote_id" not in job
            assert not (root / "calls").exists() and b"private-" not in result.stderr + listing.stdout
            health = json.loads(run("health", "--json").stdout)
            assert health["reason_counts"]["cli_launch_failed"] == 1 and "collect" not in health["hint"]
            return
        expected_thread = None if mode in ("no-ack", "no-thread") else thread
        assert job["state"] == state and job.get("remote_id") == expected_thread, (mode, job, result)
        if mode in ("account", "no-ack", "malformed"):
            assert json.loads(run("status", job["id"], "--json").stdout) == job
            assert json.loads(run("list", "--limit", "1", "--json").stdout) == [job]
            health = json.loads(run("health", "--json").stdout)
            if mode == "account":
                readings = health["account_codex_usage"]["builder"]
                stats = json.loads(run("stats", "--json").stdout)["overall"]
                for key in ("input_tokens", "output_tokens"):
                    assert readings[key] == stats[key]
                assert readings["cached_input_tokens"]["total"] == 11
            else:
                assert "usage" not in job and "account_codex_usage" not in health
        expected = compact_receipt(job["id"], code, stdout, stderr, od, ed)
        assert json.loads((root / "packet.json").read_text()) == expected, mode
        if mode == "no-receipt":
            wrong = root / "wrong.json"
            wrong.write_text(json.dumps(compact_receipt("different-job", code, stdout, stderr)))
            assert run("collect", job["id"], wrong).returncode != 0
            [unchanged] = json.loads(run("list", "--json").stdout)
            assert unchanged["state"] == "unknown", unchanged
        [workspace] = (root / "calls").read_text().splitlines()  # Never resubmit.
        assert not Path(workspace).exists()
        visible = result.stdout + result.stderr + listing.stdout + listing.stderr
        saved = b"".join(p.read_bytes() for p in store.rglob("*") if p.is_file())
        for secret in (b"private-event", b"private-diagnostic", b"private-arg", b"private-script",
                       b"private-reason"):
            assert secret not in visible and secret not in saved, (mode, secret)
        # A single completed model turn can report usage even for a conflicting
        # receipt. Never present a partial or repeated turn as the job total.
        if mode in ("bad-tool", "late-conflict", "no-ack", "oversize-stdout", "cut-event", "invalid-kind",
                    "duplicate-event", "duplicate-item", "raw-nul", "too-deep",
                    "no-thread", "no-start", "commentary-only", "malformed",
                    "failed-turn", "incomplete", "transport-error", "two-answers", "tool-turn",
                    "declined-earlier-turn", "duplicate-completion", "zero-usage"):
            assert "usage" not in job, (mode, job)
        else:
            usage = {"input_tokens": 37, "output_tokens": 5}
            if mode != "legacy":
                usage.update(cached_input_tokens=11, cache_write_input_tokens=0,
                             reasoning_output_tokens=2, total_tokens=42)
            assert job["usage"] == usage, job
        if state == "unknown":
            assert result.returncode == 125 and job["exit"] is None, (mode, result, job)
            causes = {"no-ack": "cli_no_events", "malformed": "cli_invalid_event",
                      "cut-event": "cli_output_truncated", "invalid-kind": "cli_invalid_event",
                      "incomplete": "cli_incomplete_turn", "commentary-only": "receipt_unconfirmed",
                      "oversize-stdout": "cli_output_truncated", "transport-error": "cli_exit_error"}
            if mode in ("bad-tool", "duplicate-event", "duplicate-item", "raw-nul", "too-deep"):
                causes[mode] = "cli_invalid_event"
            if mode in causes:
                report = run("health", "--json")
                assert b"private-" not in report.stdout + report.stderr and b"unverified" not in report.stdout
                health = json.loads(report.stdout)
                assert health["reason_counts"][causes[mode]] == 1, (mode, health)
                assert health["recent_failures"][0]["reason"] == causes[mode], (mode, health)
            details = {"no-receipt": "no JSON object", "partial": "missing closing brace",
                       "wrong-job": "expected job ID absent"}
            if mode in details:
                base = "No unique verified Codex receipt"
                message = f"{base} ({details[mode]})"
                assert job["message"] == message
                if mode == "wrong-job":
                    assert not result.stderr and json.loads(result.stdout) == job
                else:
                    assert not result.stdout and result.stderr == f"{job['id']} unknown {message}\n".encode()
                for token in ("unverified", "d00df00dcafef00d", expected["o"], expected["h"]):
                    assert token.encode() not in visible + saved, mode
                if mode == "wrong-job":
                    health = json.loads(run("health", "--json").stdout)
                    assert health["reason_counts"]["receipt_unconfirmed"] == 1
            if mode in ("declined", "declined-fenced"):
                message = "Codex reported it declined execution; verify the original session"
                assert job["message"] == message and message.encode() in result.stderr, mode
            else:
                assert "declined execution" not in job.get("message", "")
            assert not list(store.rglob("receipt.json")) and b"unverified" not in saved
            assert "stdout_dropped" not in job and "stderr_dropped" not in job
            return
        assert result.returncode == job["exit"] == code, (result, job)
        [out] = store.rglob("stdout")
        assert out.read_bytes() == stdout and out.with_name("stderr").read_bytes() == stderr
        assert (job["stdout_dropped"], job["stderr_dropped"]) == (od, ed)
        assert not out.with_name("receipt.json").exists()


for mode in ("bad-tool", "late-conflict", "partial", "wrong-job", "ambiguous", "no-ack", "oversize-stdout", "cut-event", "invalid-kind",
             "no-thread", "commentary-only", "no-receipt", "corrupt", "duplicate-completion",
             "tampered-exit", "failed-turn", "incomplete", "transport-error", "malformed",
             "duplicate-job", "padded-receipt", "duplicate-event", "duplicate-item", "raw-nul", "too-deep",
             "declined", "declined-first", "declined-last", "declined-escape", "two-answers",
             "declined-fenced", "declined-fenced-trailing",
             "declined-extra", "declined-duplicate", "declined-earlier-turn"):
    check(mode, ["/bin/echo", "unverified"], "unknown", 0, stdout=b"unverified\n")

check("launch-failed", ["private-arg"], "blocked", None)
check("noisy-stderr", ["/bin/sh", "-c", "printf job >&2; exit 23"], "failed", 23, stderr=b"job")
check("timeout", ["/bin/sleep", "5"], "failed", 124)
for mode in ("fenced", "no-start", "tool-turn", "zero-usage", "big-tool"):
    check(mode, ["/bin/echo", "ok"], "done", 0, stdout=b"ok\n")
check("legacy-receipt", ["/bin/echo", "old"], "done", 0, stdout=b"old\n")
# Validate both the current wire format and imports of pre-compact replies.
for tail in (0, 3):
    for mode in ("compact", "legacy-receipt"):
        check(mode, ["/bin/sh", "-c", "printf abcdef; printf xyz12 >&2; exit 23"],
              "failed", 23, stdout=b"abcdef", stderr=b"xyz12", tail=tail)
check("environment", ["/bin/echo", "--env", "literal"], "done", 0, stdout=b"--env literal\n")
piped = br'''# private-script
printf 'piped <%s>\n' "$1"
'''
for mode in ("stdin", "account"):
    check(mode, ["two words", "private-arg"], "done", 0,
          stdin_script=piped, stdout=b"piped <two words>\n")
literal = ["", "two words", "$HOME", "$(echo expanded)", "*", "a'b", "a\nb", "--provider"]
python_args = [*literal, "雨"]
check("python", python_args, "failed", 23, stdin_script=br'''# private-script
import os, sys
sys.stdout.buffer.write(b"\0".join(map(os.fsencode, sys.argv[1:])))
sys.stderr.buffer.write(b"err\0\xff\n")
sys.exit(23)
''', stdout=b"\0".join(arg.encode() for arg in python_args), stderr=b"err\0\xff\n")
check("backfill", ["/usr/bin/printf", "<%s>", *literal], "done", 0,
      stdout="".join(f"<{value}>" for value in literal).encode())
check("legacy", ["two words", "private-arg"], "failed", 17, script=r'''
# private-script
printf '%s' "$1"
printf 'err\000or\n' >&2
exit 17
''', stdout=b"two words", stderr=b"err\0or\n")
