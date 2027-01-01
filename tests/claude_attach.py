"""Exercise automatic Claude receipt collection with a read-only fake terminal."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


binary = Path(sys.argv[1]).resolve()
session = "session_01ABCDEFGHIJKLMNOPQRSTUV"
fake = r'''
import json, os, sys
from pathlib import Path

def receipt_digest(row):
    from base64 import b64encode
    from hashlib import sha256
    payload = "\n".join(str(row[key]) for key in ("job", "exit", "o", "od", "e", "ed"))
    return b64encode(sha256(payload.encode("ascii")).digest()).decode("ascii")

root = Path(__file__).parent.parent
mode = (root / "mode").read_text()
receipt = root / "receipt"
tool = Path(__file__).name
args = sys.argv[1:]
with (root / "trace").open("a") as trace:
    print(json.dumps([tool, *args]), file=trace)

if tool == "claude":
    if args == ["auth", "status", "--json"]:
        print('{"loggedIn":true,"authMethod":"claude.ai"}')
    elif args == ["--help"]:
        print("  --safe-mode  Disable customizations")
        print("  --ax-screen-reader  Use screen reader mode")
        if mode == "mixed-help":
            print("  -c, --cloud [description]  Submit a task")
        if mode == "legacy-help":
            print("  --cloud [description]  Create a cloud session with the given description")
        elif mode == "unrelated-help":
            print("  --cloud [description|session_id|url]  Cannot attach to an existing session")
            print("  --other  Start another tool or attach to an existing one")
        elif mode == "wrapped-help":
            print("  --cloud [description|session_id|url]  Create a cloud session with the given")
            print("                                        description, or attach to an")
            print("                                        existing one by session ID or")
            print("                                        claude.ai/code URL")
        else:
            print("  --cloud [description|session_id|url]  Create a cloud session with the given "
                  "description, or attach to an existing one by session ID or claude.ai/code URL")
    else:
        assert args[:-1] == ["--safe-mode", "--effort", "low", "--cloud"]
        assert "python3 -I -B stratopass_job.py" in args[-1]
        assert not receipt.exists() and "CLAUDE_CODE_REMOTE" not in os.environ
        assert {p.name for p in Path.cwd().iterdir()} == {".git", "stratopass_job.py"}
        import subprocess
        data = subprocess.check_output([sys.executable, "-I", "-B", "stratopass_job.py"],
                                       env=dict(os.environ, CLAUDE_CODE_REMOTE="true"), timeout=4)
        row = json.loads(data)
        assert set(row) == {"job", "exit", "o", "od", "e", "ed", "h"}
        assert row["exit"] == 23 and row["h"] == receipt_digest(row)
        receipt.write_bytes(data)
        if mode == "valid":
            # A late label after a carriage return, with no final newline.
            print("x" * (1024 * 1024 + 3) + "\rSession ID: " + session, end="", file=sys.stderr)
        elif mode == "echo":
            # A continuation is not a fresh label. Only the split URL is valid.
            noise = "x" * (4096 - 192) + "Session ID: session_FakeSession12345 "
            print(noise.ljust(4089, "x") + " https://claude.ai/code/" + session + "?private")
        elif mode == "wrapped-help":
            # A complete, agreeing reply stays usable despite trailing progress.
            print("Session ID:", session)
            print("x" * 70000)
            print("https://claude.ai/code/" + session, file=sys.stderr)
        else:
            print("Session ID:", session)
        if mode == "failed-submit":
            sys.exit(1)  # A session and valid receipt exist despite the CLI failure.
    sys.exit()

assert tool == "tmux" and args[:4] == ["-u", "-f", "/dev/null", "-S"]
socket = Path(args[4])
action = args[5:]
if action[0] == "new-session":
    assert socket.is_absolute() and not (socket.parent.stat().st_mode & 0o077)
    assert action[:6] == ["new-session", "-d", "-x", "4096", "-y", "80"]
    assert Path(action[6]).name == "claude"
    assert action[7:] == ["--safe-mode", "--ax-screen-reader", "--cloud", session]
    (root / "started").touch()
elif action == ["capture-pane", "-p", "-J"]:
    first = not (root / "captured").exists()
    (root / "captured").touch()
    if mode == "transient-capture":
        if first:
            sys.exit(1)
    elif mode == "persistent-capture" or (not first and mode not in
                                          ("history", "conflict-scroll", "third-copy")):
        sys.exit(1)  # A rejected or disconnected pane also disappears on the next poll.
    if mode == "unsupported":
        print("Error: Attaching to an existing cloud session is not supported in this version.")
    elif mode == "login":
        print("PLEASE run\n   /login")
    elif mode != "disconnected":
        data = json.loads(receipt.read_bytes())
        if mode == "wrong-id" or (mode == "history" and first):
            data["job"] = ("1" if data["job"][0] == "0" else "0") + data["job"][1:]
            data["h"] = receipt_digest(data)
        elif mode == "bad-digest":
            data["h"] = ("B" if data["h"][0] == "A" else "A") + data["h"][1:]
        elif mode == "legacy-receipt":
            from base64 import b64decode
            from hashlib import sha256
            old = dict(job=data["job"], exit=data["exit"])
            for key, name in (("o", "stdout"), ("e", "stderr")):
                old[name] = data[key]
                old[name + "_dropped"] = data[key + "d"]
                old[name + "_sha256"] = sha256(b64decode(data[key], validate=True)).hexdigest()
            data = old
        line = json.dumps(data, separators=(",", ":"))
        if mode == "wrapped-id":
            split = line.index(data["job"]) + 7
            line = "│ " + line[:split] + " │\n│ " + line[split:] + " │"
        elif mode == "escaped-id":
            line = line.replace(data["job"], "\\u%04x" % ord(data["job"][0]) + data["job"][1:], 1)
        if mode in ("legacy-receipt", "bad-digest"):
            (root / "captured").write_text(line)
        if mode == "trust-first":
            print("Do you\n  TRUST this folder?")
        print(line)
        if mode == "login-last":
            print("PLEASE run\n   /login")
        elif mode == "stderr-prompt":
            print("Do you trust the files?", file=sys.stderr)
        # The same pane may contain both the tool output and Claude's final reply.
        if mode == "echo":
            print(line)
        elif mode == "third-copy" and first:
            print(line)
            print(line)
        elif mode == "conflict" or (mode == "conflict-scroll" and first):
            data["exit"] = 0
            data["h"] = receipt_digest(data)
            print(json.dumps(data, separators=(",", ":")))
        elif mode == "truncated-echo":
            print(line[:-1])
elif action != ["kill-server"]:
    sys.exit(99)
'''


def check(mode):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        tools = root / "bin"
        tools.mkdir()
        (root / "mode").write_text(mode)
        (tools / "git").symlink_to(shutil.which("git"))
        (tools / "python3").symlink_to(sys.executable)
        for name in ("claude", "tmux"):
            if name == "tmux" and mode == "no-tmux":
                continue
            tool = tools / name
            tool.write_text(f"#!{sys.executable} -IS\nsession = {session!r}\n" + fake)
            tool.chmod(0o700)
        env = dict(HOME=tmp, PATH=str(tools), STRATO_STATE=str(root / "state"))

        def cli(*args):
            return subprocess.run([binary, *args], cwd=root, env=env, stdin=subprocess.DEVNULL,
                                  capture_output=True, timeout=8)

        out, err = b"out\0\xff\n", b"\xfeerr\0"
        program = ("import os\n"
                   "with open(os.path.join(os.environ['HOME'], 'runs'), 'ab') as runs: runs.write(b'x')\n"
                   f"os.write(1, {out!r}); os.write(2, {err!r}); raise SystemExit(23)")
        result = cli("run", "--provider", "claude", "--timeout", "5", "--",
                     sys.executable, "-I", "-c", program)
        [job] = json.loads(cli("list", "--json").stdout)
        assert job["remote_id"] == session and job["url"] == "https://claude.ai/code/" + session, job
        if mode == "legacy-receipt":
            shown = json.loads((root / "captured").read_bytes())
            assert "h" not in shown and {"stdout_sha256", "stderr_sha256"} <= shown.keys()
        manual = mode not in ("valid", "echo", "wrapped-help", "wrapped-id", "escaped-id",
                              "legacy-receipt", "transient-capture", "history")
        if manual:
            state = "unknown" if mode == "failed-submit" else "awaiting_receipt"
            assert job["state"] == state and job["exit"] is None, (mode, job)
            assert result.returncode == 125 and not result.stdout and err not in result.stderr, (mode, result)
            if mode != "failed-submit":
                recovery = f"collect {job['id']} -"
                assert recovery in job["message"] and recovery.encode() in result.stderr, (mode, job)
            assert job["url"].encode() in result.stderr, (mode, result)
            # Distinguish the fallback paths without pinning the full diagnostic.
            hint = {"legacy-help": "support", "mixed-help": "support",
                    "unsupported": "interaction", "login": "interaction",
                    "disconnected": "tmux"}.get(mode)
            if hint:
                assert hint in job["message"].lower(), (mode, job)
            if mode == "bad-digest":
                # Prove the pane delivered a compact receipt with only its digest changed.
                original = json.loads((root / "receipt").read_bytes())
                shown = json.loads((root / "captured").read_bytes())
                assert shown.pop("h") != original.pop("h") and shown == original
            if mode in ("bad-digest", "failed-submit", "persistent-capture", "trust-first",
                        "login-last", "stderr-prompt", "conflict-scroll", "third-copy"):
                directory = root / "state" / "jobs" / job["id"]
                for name in ("stdout", "stderr", "receipt.json"):
                    assert not (directory / name).exists(), name
                pending = cli("result", job["id"], "--require-complete")
                assert pending.returncode == 125 and not pending.stdout and err not in pending.stderr, pending
            result = cli("collect", job["id"], root / "receipt")
            job = json.loads(cli("status", job["id"], "--json").stdout)
        assert job["state"] == "failed" and job["exit"] == 23, (mode, job)
        assert bool(job.get("manual")) == manual, (mode, job)
        assert (result.returncode, result.stdout, result.stderr) == (23, out, err), (mode, result)
        logs = cli("logs", job["id"])
        assert (logs.returncode, logs.stdout, logs.stderr) == (0, out, err), (mode, logs)
        if mode in ("legacy-receipt", "bad-digest"):
            replay = cli("result", job["id"], "--require-complete")
            assert (replay.returncode, replay.stdout, replay.stderr) == (23, out, err), (mode, replay)
        assert (root / "runs").read_bytes() == b"x", mode

        calls = [json.loads(line) for line in (root / "trace").read_text().splitlines()]
        claude = [c[1:] for c in calls if c[0] == "claude"]
        assert sum("--cloud" in c for c in claude) == 1, mode
        assert (["--help"] in claude) == (mode != "failed-submit"), mode
        tmux = [c[1:] for c in calls if c[0] == "tmux"]
        if mode in ("legacy-help", "mixed-help", "unrelated-help", "no-tmux", "failed-submit"):
            assert not tmux, tmux
            return
        assert (root / "started").exists() and (root / "captured").exists(), (mode, tmux)
        assert all(c[:5] == tmux[0][:5] for c in tmux), tmux
        actions = [c[5:] for c in tmux]
        assert actions[0][0] == "new-session" and actions[-1] == ["kill-server"], actions
        # Reject all input, including approval keys, even if the caller ignored an error.
        captures = actions[1:-1]
        # A normal capture can precede one failed read and its single retry.
        limit = 3 if mode in ("disconnected", "wrong-id", "bad-digest", "conflict", "truncated-echo") else 2
        assert 1 <= len(captures) <= limit and all(c == ["capture-pane", "-p", "-J"] for c in captures), actions
        if mode in ("trust-first", "login-last", "stderr-prompt", "conflict-scroll", "third-copy"):
            assert len(captures) == 1, (mode, actions)
        if mode in ("transient-capture", "persistent-capture", "history"):
            assert len(captures) == 2, (mode, actions)


for case in ("valid", "wrapped-id", "escaped-id", "wrapped-help", "echo", "legacy-receipt", "conflict",
             "truncated-echo", "legacy-help", "unsupported", "wrong-id", "bad-digest", "disconnected",
             "login", "mixed-help", "unrelated-help", "no-tmux", "failed-submit", "transient-capture",
             "persistent-capture", "trust-first", "login-last", "stderr-prompt", "conflict-scroll",
             "third-copy", "history"):
    print(f"Claude attachment case {case}", flush=True)
    check(case)
