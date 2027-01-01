"""Exercise read-only Claude attachment using native Windows fixtures only."""
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


if os.name != "nt":
    sys.exit(0)

cli, fixture = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
git = shutil.which("git.exe")
assert git, "The Windows Claude fixture needs Git for Windows"
git = Path(git).resolve(strict=True)
if (git.parent / "claude.exe").exists():
    raise RuntimeError("Keep real Claude off the fixture PATH")

session = "cse_0123456789abcdef"
submitted = "init auth add commit submit"
attached = submitted + " help attach"

with tempfile.TemporaryDirectory(prefix="stratopass claude ") as tmp:
    root = Path(tmp).resolve()
    # The profile names the fake Claude by absolute path outside the caller and PATH.
    tools = root / "tools 雪"
    tools.mkdir()
    shutil.copyfile(fixture, tools / "git.exe")
    fake = root / "private bin 雪" / "offline Claude 雪.EXE"
    fake.parent.mkdir()
    shutil.copyfile(fixture, fake)
    config = root / "profiles 雪.json"
    profile = dict(provider="claude", bin=str(fake), tail=32768, timeout=3)
    config.write_text(json.dumps({"profiles": {"offline": profile}}), encoding="utf-8")

    def check(mode, state, steps=attached, remote=session, code=None):
        case = root / mode
        case.mkdir()
        store = case / "job state 雪"
        # Use native Git for the non-attachable session and fast doubles elsewhere.
        real_git = mode == "short-id"
        git_dir = git.parent if real_git else tools
        # Never inherit the CI runner's account, Git configuration or search path.
        base = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT")
                if key in os.environ}
        base.update(PATH=f'"{git_dir}"', HOME=str(case), USERPROFILE=str(case), APPDATA=str(case),
                    LOCALAPPDATA=str(case), TMP=str(case), TEMP=str(case))
        (case / ".gitconfig").write_text("[invalid\n", encoding="ascii")
        env = dict(base, STRATO_STATE=str(store), STRATO_CONFIG=str(config),
                   STRATO_ACCOUNTS=str(case / "accounts.json"), Git_Dir=str(case / ".git"),
                   gIt_InDeX_FiLe=str(case / "index"), GiT_CoNfIg_CoUnT="invalid",
                   GIT_WORK_TREE=str(case), OLDPWD="untrusted", Claude_Code_Remote="true",
                   Anthropic_Api_Key="dummy", ANTHROPIC_AUTH_TOKEN="dummy",
                   ANTHROPIC_BASE_URL="https://offline.invalid")

        def invoke(*args):
            return subprocess.run([cli, *args], cwd=case, env=env, stdin=subprocess.DEVNULL,
                                  capture_output=True, timeout=30)

        result = invoke("run", "--profile", "offline", "--json", "--", "never-execute", "private-arg")
        assert not result.stderr and result.returncode == (125 if code is None else code), (mode, result)
        job = json.loads(result.stdout)
        assert (job["state"], job["exit"]) == (state, code), (mode, job)
        assert job.get("remote_id") == remote and not job.get("manual"), (mode, job)
        assert job.get("url") == ("https://claude.ai/code/" + remote if remote else None), job
        assert b"untrusted-query" not in result.stdout and b"private-arg" not in result.stdout
        directory = store / "jobs" / job["id"]
        assert not (directory / "claude-work").exists() and not (directory / "claude.owner").exists()
        assert not (case / ".git").exists() and not (case / "index").exists(), mode
        if real_git:
            snapshot = directory / "snapshot"
            assert {p.name for p in snapshot.iterdir()} == {".git", "stratopass_job.py"}

            clean = dict(base, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=str(case / "empty-config"),
                         GIT_CEILING_DIRECTORIES=str(directory), GIT_TERMINAL_PROMPT="0")

            def inspect(*args):
                return subprocess.check_output([git, *args], cwd=snapshot, env=clean,
                                               stdin=subprocess.DEVNULL, timeout=10).splitlines()

            assert inspect("rev-list", "--count", "--all") == [b"1"]
            assert inspect("ls-tree", "-r", "--name-only", "HEAD") == [b"stratopass_job.py"]
            assert not inspect("remote") and not inspect("status", "--porcelain")

        replay = invoke("result", job["id"], "--require-complete")
        if code is None:
            assert replay.returncode == 125 and not replay.stdout, (mode, replay)
            assert not any((directory / name).exists() for name in ("stdout", "stderr", "receipt.json"))
            if state == "awaiting_receipt":
                assert f"collect {job['id']} -" in job["message"], job
        else:
            # The success receipt exceeds the Windows reader's 16 KiB buffer.
            out = b"out\0\xff\n" + (b"x" * 16384 if mode == "success" else b"")
            assert (replay.returncode, replay.stdout, replay.stderr) == (code, out, b"err\0\x1a\r\n"), mode
            assert job["stdout_dropped"] == job["stderr_dropped"] == 0, job
        if mode in ("conflict", "corrupt"):
            rows = [json.loads(line) for line in (case / "sent").read_bytes().splitlines()]
            assert [row["exit"] for row in rows] == ([23, 0] if mode == "conflict" else [0])
            for row in rows:
                assert row["job"] == job["id"]
                fields = "\n".join(str(row[k]) for k in ("job", "exit", "o", "od", "e", "ed"))
                digest = base64.b64encode(hashlib.sha256(fields.encode("ascii")).digest()).decode("ascii")
                assert (digest == row["h"]) == (mode == "conflict"), mode

        if mode == "corrupt":
            rows[0]["exit"] = 23
            corrected = case / "verified.json"
            corrected.write_text(json.dumps(rows[0]), encoding="ascii")
            collected = invoke("collect", job["id"], corrected, "--json")
            assert collected.returncode == 23 and not collected.stderr, collected
            final = json.loads(collected.stdout)
            assert final["manual"] and final["remote_id"] == remote
            assert (final["id"], final["state"], final["exit"]) == (job["id"], "failed", 23)
            replay = invoke("result", job["id"], "--require-complete")
            assert (replay.returncode, replay.stdout, replay.stderr) == (23, b"out\0\xff\n", b"err\0\x1a\r\n")

        calls = (case / "trace").read_text(encoding="ascii").splitlines()
        assert calls == ["call " + step for step in steps.split()], (mode, calls)

    check("signed-out", "blocked", "init auth", None)
    for case in ("malformed", "two-ids"):
        check(case, "unknown", submitted, None)
    check("submit-error", "unknown", submitted)
    check("short-id", "awaiting_receipt", "auth submit", "session_ABCDEFGH")
    for case in ("legacy", "mixed-help"):
        check(case, "awaiting_receipt", submitted + " help")
    check("success", "done", code=0)
    check("failure", "failed", remote="session_01ABCDEFGHIJKLMNOPQRSTUV", code=23)
    for case in ("wrong-job", "corrupt", "partial", "conflict", "trust", "attach-error"):
        check(case, "awaiting_receipt")
