"""Offline Claude checks using a fake CLI and the actual guarded job wrapper."""
from base64 import b64decode, b64encode
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

binary = Path(sys.argv[1]).resolve()
git_path = shutil.which("git")
assert git_path, "The offline Claude fixture needs Git"
fake = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
from pathlib import Path

def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()

# The adapter reports "blocked" for both a rejected login and a failed
# command. Record every call except harmless initialization for the test.
if "PREFLIGHT" in os.environ:
    tool = Path(__file__).name
    if tool == "git" and sys.argv[1:2] == ["init"]:
        Path(".git").mkdir()
        sys.exit(0)
    with open(os.environ["PREFLIGHT"], "a") as trace:
        print(json.dumps([tool, sys.argv[1:], Path("stratopass_job.py").exists()]), file=trace)
    if tool == "git":
        sys.exit(99)

if sys.argv[1:] == ["auth", "status", "--json"]:
    print(os.environ["AUTH"])
    sys.exit(0)
if sys.argv[1:] == ["--help"]:
    # Simulate a CLI that can submit but cannot attach to a cloud session.
    print("--cloud [description]")
    sys.exit(0)

with open(os.environ["CALLS"], "a") as calls:
    print(Path.cwd(), file=calls)
assert "--cloud" in sys.argv and "--safe-mode" in sys.argv
# The real CLI refuses to create a session without a terminal.
assert all(os.isatty(fd) for fd in (0, 1, 2)) and os.getsid(0) == os.getpid()
assert os.environ["CLAUDE_CODE_ASK_BEFORE_CLOUD_UPLOAD"] == os.environ.get("EXPECT_ASK", "0")
assert "--teleport" not in sys.argv and "-p" not in sys.argv
prompt = sys.argv[sys.argv.index("--cloud") + 1]
assert "python3 -I -B stratopass_job.py" in prompt
assert len(prompt) < 200 and "a $b" not in prompt and "caller-private" not in prompt
assert all("private-python-source" not in arg for arg in sys.argv)
assert "CLAUDE_CODE_REMOTE" not in os.environ and "ANTHROPIC_API_KEY" not in os.environ
assert Path(git("rev-parse", "--show-toplevel")).samefile(Path.cwd())
assert git("rev-list", "--count", "--all") == "1"
assert not Path(".git/logs/HEAD").exists()
assert not Path(".git/logs/refs/heads/main").exists()
assert git("ls-tree", "-r", "--name-only", "HEAD") == "stratopass_job.py"
assert not git("remote") and not git("status", "--porcelain")
assert {p.name for p in Path.cwd().iterdir()} == {".git", "stratopass_job.py"}
assert not Path(".git/caller-template").exists()
assert "caller-private" not in git("show", "HEAD:stratopass_job.py")
assert any('"submitting"' in p.read_text() for p in Path(os.environ["STRATO_STATE"]).rglob("*.json"))
if os.environ.get("VERIFY_GUARD"):
    cmd = [sys.executable, "-I", "-B", "stratopass_job.py"]
    for env in (os.environ, dict(os.environ, CLAUDE_CODE_REMOTE="false")):
        denied = subprocess.run(cmd, env=env, capture_output=True, timeout=4)
        assert denied.returncode == 125 and not denied.stdout
    cloud = dict(os.environ, CLAUDE_CODE_REMOTE="true")
    receipt = subprocess.check_output(cmd, env=cloud, timeout=4)
    Path(os.environ["CALLS"]).with_name("receipt").write_bytes(receipt)
print(os.environ["ACK"], flush=True)
if "WAIT_FOR_ANSWER" in os.environ:
    sys.stdin.read()
if "PAD_ACK" in os.environ:
    # A different URL after a long progress line must invalidate the early ID.
    print("x" * (1024 * 1024 + 3), file=sys.stderr)
    print("https://claude.ai/code/session_LateConflict1234", end="", file=sys.stderr, flush=True)
    Path(os.environ["PAD_ACK"]).touch()
sys.exit(int(os.environ["SUBMIT_EXIT"]))
'''


def receipt_digest(row):
    fields = ("job", "exit", "o", "od", "e", "ed")
    payload = "\n".join(str(row[key]) for key in fields).encode("ascii")
    return b64encode(sha256(payload).digest()).decode("ascii")


def check(ack, state, session=None, *, recover=False, missing_git=False, method="claude.ai", logged_in=True,
          large=False, python_stdin=False, ambiguous=False, submit_exit=0, pad_ack=False, question=None):
    with tempfile.TemporaryDirectory() as path:
        root = Path(path)
        tools = root / "bin"
        tools.mkdir()
        # Use the test interpreter and selected Git even on Homebrew runners.
        (tools / "python3").symlink_to(sys.executable)
        rejected = not logged_in or method == "api_key"
        if rejected:
            (tools / "git").write_text(fake)
            (tools / "git").chmod(0o700)
        elif not missing_git:
            (tools / "git").symlink_to(Path(git_path).absolute())
        (tools / "claude").write_text(fake)
        (tools / "claude").chmod(0o700)
        template = root / "template"
        template.mkdir()
        (template / "caller-template").touch()
        (root / "private").write_text("caller-private")
        git_config = root / ".config" / "git"
        git_config.mkdir(parents=True)
        (git_config / "ignore").write_text("*.py\n")
        calls = root / "calls"
        env = dict(PATH=str(tools),
                   HOME=path, STRATO_STATE=str(root / "state"), ACK=ack, CALLS=str(calls),
                   AUTH=json.dumps({"loggedIn": logged_in, "authMethod": method}),
                   CLAUDE_CODE_REMOTE="true", ANTHROPIC_API_KEY="fake",
                   GIT_DIR=str(root / ".git"), GIT_WORK_TREE=path, GIT_TEMPLATE_DIR=str(template),
                   GIT_INDEX_FILE=str(root / "index"), GIT_CONFIG_COUNT="1",
                   GIT_CONFIG_KEY_0="remote.origin.url", GIT_CONFIG_VALUE_0="caller-private")
        if rejected:
            env["PREFLIGHT"] = str(root / "preflight")

        def cli(*args, data=""):
            return subprocess.run([binary, *args], cwd=root, env=env, timeout=15, text=True,
                                  input=data, capture_output=True)

        args = ["--", "/bin/echo", "a $b"]
        data = ""
        if large:
            # This would exceed the per-argument Linux execve limit on 4 KiB pages.
            (root / "large.sh").write_text("#" + "x" * 180000 + "\necho 'a $b'\n")
            args = ["--script", "large.sh"]
        elif python_stdin:
            args = ["--python", "-", "--", "", "--json", "a $b\nPY\n$(echo expanded)"]
            data = '''# private-python-source
import sys
literal = """a $b
PY
$(echo expanded)"""
assert sys.argv[1:] == ["", "--json", literal]
assert sys.stdin.buffer.read() == b""
print(literal.splitlines()[0])
'''
        env["SUBMIT_EXIT"] = str(submit_exit)
        if pad_ack:
            env["PAD_ACK"] = str(root / "ack-written")
        if session or recover:
            env["VERIFY_GUARD"] = "1"
        if question:
            env["WAIT_FOR_ANSWER"] = "1"
            env["CLAUDE_CODE_ASK_BEFORE_CLOUD_UPLOAD"] = env["EXPECT_ASK"] = "1"
            # Leftovers from an interrupted job must never reach the next upload.
            shared = root / "state" / "claude-workspace"
            shared.parent.mkdir(mode=0o700)
            shared.mkdir(mode=0o700)
            (shared / "leftover").write_text("caller-private")
        result = cli("run", "--provider", "claude", *args, data=data)
        assert result.returncode == 125 and not result.stdout, result
        listing = cli("list", "--json")
        assert listing.returncode == 0, listing
        [job] = json.loads(listing.stdout)
        assert job["state"] == state and job["exit"] is None, (job, result)
        if state == "unknown":
            assert "Do not resubmit" in job["message"] and job["message"] in result.stderr
            assert f"stratopass collect {job['id']} -" in job["message"]
        if question:
            [workspace] = calls.read_text().splitlines()
            assert Path(workspace).samefile(shared) and not any(shared.iterdir())
            assert question in job["message"], job
            if "trust" in question:
                assert "cd '" + str(shared) + "' && 'claude'" in job["message"], job
        elif state == "blocked":
            assert not calls.exists()
            if rejected:
                events = [json.loads(line) for line in (root / "preflight").read_text().splitlines()]
                assert events == [["claude", ["auth", "status", "--json"], False]], events
        else:
            [workspace] = calls.read_text().splitlines()
            assert not any(Path(workspace).iterdir())
        if python_stdin:
            assert job["script"] is True and job["python_script"] is True
            directory = root / "state" / "jobs" / job["id"]
            assert not (directory / "script").exists() and not (directory / "claude.owner").exists()
            assert "private-python-source" not in listing.stdout + result.stderr
            assert not any(b"private-python-source" in p.read_bytes() for p in directory.rglob("*") if p.is_file())
        assert not (root / ".git").exists() and not (root / "index").exists()
        if session:
            assert job["remote_id"] == session
            assert job["url"] == "https://claude.ai/code/" + session
            assert job["url"] in result.stderr and job["id"] in result.stderr
        else:
            assert "remote_id" not in job and "url" not in job
        if session or recover:
            receipt = (root / "receipt").read_text()
            row = json.loads(receipt)
            assert set(row) == {"job", "exit", "o", "od", "e", "ed", "h"}
            assert (row["job"], row["exit"], row["od"], row["ed"]) == (job["id"], 0, 0, 0)
            assert b64decode(row["o"], validate=True) == b"a $b\n"
            assert b64decode(row["e"], validate=True) == b""
            assert row["h"] == receipt_digest(row)
            if ambiguous:
                # Both receipts must be independently valid for the ambiguity check.
                conflict = dict(row, exit=23)
                conflict["h"] = receipt_digest(conflict)
                refused = cli("collect", job["id"], "-", data=receipt + "\n" + json.dumps(conflict))
                assert refused.returncode == 125 and not refused.stdout, refused
                assert json.loads(cli("status", job["id"], "--json").stdout) == job
            collected = cli("collect", job["id"], "-", data=receipt)
            assert (collected.returncode, collected.stdout, collected.stderr) == (0, "a $b\n", "")
            final = json.loads(cli("status", job["id"], "--json").stdout)
            assert final["state"] == "done" and final["manual"] and final.get("remote_id") == session
            assert calls.read_text().splitlines() == [workspace]
        if pad_ack:
            assert (root / "ack-written").exists()
            assert ack.rsplit("/", 1)[-1] not in listing.stdout + result.stderr
        assert "untrusted-query" not in listing.stdout + result.stderr


# The wrapper ran, but the CLI returned no session ID. Recover without another cloud call.
check("", "unknown", recover=True, ambiguous=True)
check("", "blocked", missing_git=True)
check("", "blocked", logged_in=False)
check("", "blocked", method="api_key")
check("sent without a usable identifier", "unknown")
# The window ends at a plausible ID, but the following slash invalidates it.
link = "https://claude.ai/code/cse_0123456789abcdef"
check((" " + link).rjust(4096, "x") + "/../../other", "unknown")
# The overlap starts at the URL. A redirect target is not an acknowledgement.
prefix = "https://example.invalid/?next".rjust(4096 - 192 - 1)
check((prefix + "=" + link).ljust(4096), "unknown")
# Neither a nested link nor a conflicting standalone link permits picking the later label.
for separator in ("=", " "):
    check((prefix + separator + link).ljust(4096) + "\rSession ID: session_ABCDEFGH", "unknown")
check("Session ID: session_ABCDEFGH\nhttps://claude.ai/code/cse_abcdefgh", "unknown")
check("Session ID: session_ABCDEFGH", "awaiting_receipt", "session_ABCDEFGH", ambiguous=True)
check("Session ID: session_PYTHON01", "awaiting_receipt", "session_PYTHON01", python_stdin=True)
check("Session ID: cse_0123456789abcdef\nView: https://claude.ai/code/cse_0123456789abcdef?untrusted-query",
      "awaiting_receipt", "cse_0123456789abcdef", large=True)
# The command may have reached the cloud before the CLI failed.
check("https://claude.ai/code/cse_0123456789abcdef", "unknown", "cse_0123456789abcdef", submit_exit=1)
# Check both pipes through EOF, even when submission fails.
check("https://claude.ai/code/cse_0123456789abcdef", "unknown", submit_exit=1, pad_ack=True)
check("Session ID: session_0123456789abcdef\nhttps://claude.ai/code/cse_0123456789abcdef",
      "unknown", submit_exit=1)
# Claude draws the spaces in its questions as cursor movements and waits for an answer.
check("\x1b7\x1b[r\x1b8\x1b[?25l\r\r\n\x1b[2G\x1b[1mTrust\x1b[8Gthis\x1b[13Gfolder?\x1b[m\r\n"
      "\x1b]8;;https://code.claude.com/docs\x1b\\Learn more\x1b]8;;\x07", "blocked", question="trust")
check("Upload this repository to Anthropic?", "blocked", question="CLAUDE_CODE_ASK_BEFORE_CLOUD_UPLOAD=0")
check("Choose the text style that looks best with your terminal", "blocked", question="setup")
check("\x1b[>4m\x1b[K\x1b[11ACreated cloud session: Run job\r\n"
      "View:\x1b[7G\x1b]8;;https://claude.ai/code/session_0123456789abcdef?from=cli\x07"
      "\x1b[2mhttps://claude.ai/code/session_0123456789abcdef\x1b[22m\x1b]8;;\x07\x1b(B\x0f\r\n"
      "Resume with: claude --teleport session_0123456789abcdef", "awaiting_receipt", "session_0123456789abcdef")
