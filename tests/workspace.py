"""Offline coverage for --pass-env and --check-git."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


cli = Path(sys.argv[1]).resolve()
# Each fake host drops the caller's variable so only --pass-env can supply it.
ssh = """#!/bin/sh
while [ "$1" != -- ]; do shift; done
unset COPIED
cd "$HOME/vm" && exec /bin/sh -c "$3"
"""
codex = """#!/usr/bin/env python3
import json, os, subprocess, sys
packet = sys.stdin.read().split("<<'PY'\\n", 1)[1].rsplit("\\nPY\\n", 1)[0]
env = {k: v for k, v in os.environ.items() if k not in ("COPIED", "GIT_CEILING_DIRECTORIES")}
receipt = subprocess.check_output([sys.executable, "-I", "-"], input=packet.encode(),
                                  cwd=os.environ["HOME"] + "/vm", env=env).decode()
open(os.environ["HOME"] + "/receipt", "w").write(receipt)
def event(kind, **fields):
    print(json.dumps(dict(type=kind, **fields)))
event("thread.started", thread_id="019abcde-1234-7123-8123-123456789abc")
if os.environ.get("LOSE"):
    sys.exit(1)
event("turn.started")
event("item.completed", item=dict(type="agent_message", phase="final_answer", text=receipt))
event("turn.completed", usage=dict(input_tokens=10, cached_input_tokens=0, output_tokens=5))
"""

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp).resolve()
    for name, text in (("ssh", ssh), ("codex", codex)):
        (root / name).write_text(text)
        (root / name).chmod(0o700)
    value = "it's \"q\" $HOME \\ `id`\nline2 é"
    env = dict(HOME=str(root), STRATO_STATE=str(root / "state"), COPIED=value,
               PATH=f"{root}{os.pathsep}{os.environ['PATH']}", GIT_CEILING_DIRECTORIES=str(root),
               GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    local, vm = root / "local", root / "vm"

    def git(cwd, *args):
        return subprocess.check_output(["git", *args], cwd=cwd, env=env, text=True,
                                       stderr=subprocess.DEVNULL).strip()

    def invoke(*args, code=0, cwd=None, data=b"", **extra):
        result = subprocess.run([cli, *args], cwd=cwd or local, env=dict(env, **extra), input=data,
                                capture_output=True, timeout=15)
        assert result.returncode == code, (args, result)
        return result.stdout.decode(), result.stderr.decode()

    local.mkdir()
    plain = root / "plain"
    plain.mkdir()
    git(local, "init", "-q")
    invoke("run", "-w", "vm", "--check-git", "--", "true", code=125)  # No commit yet.
    (local / "app.py").write_text("x = 1\n")
    git(local, "add", ".")
    git(local, "commit", "-qm", "one")
    git(root, "clone", "-q", str(local), str(vm))
    head = git(local, "rev-parse", "HEAD")[:12]
    hosts = [["-w", "vm"], ["-w", "vm", "--capture", "4096"], ["--provider", "codex-agent"]]

    for bad in (["--pass-env", "UNSET_NAME"], ["--pass-env", "1X=a"], ["--pass-env", "=a"],
                ["--pass-env", "A-B=c"], ["--pass-env", "A=1", "--pass-env", "A=2"],
                ["--pass-env", "A=" + "x" * 20000], ["--check-git", "--check-git"],
                ["--check-git", "--file", "app.py"], ["--check-git", "--capture", "64"],
                ["--cwd", "--check-git"]):
        invoke("run", "-w", "vm", *bad, "--", "true", code=125)
    for provider in ("local", "claude"):
        invoke("run", "--provider", provider, "--check-git", "--", "true", code=125)
    invoke("run", "-w", "vm", "--check-git", "--", "true", code=125, cwd=plain)
    assert not (root / "state").exists()

    # The limit includes the name and counts UTF-8 bytes.
    limit = "X=" + "é" * 8191 + "a"
    invoke("run", "--provider", "local", "--pass-env", limit, "--dry-run", "--", "true")
    invoke("run", "--provider", "local", "--pass-env", limit + "a", "--dry-run", "--", "true", code=125)

    flags = ["--pass-env", "COPIED", "--pass-env", "MODE=a=b", "--pass-env", "EMPTY="]
    show = "import json, os, sys; print(json.dumps([os.environ.get(k) for k in ('COPIED', 'MODE', 'EMPTY')]))"
    expected = [value, "a=b", ""]
    plan, _ = invoke("run", "-w", "vm", *flags, "--check-git", "--dry-run", "--json", "--", "true")
    assert json.loads(plan)["env_vars"] == 3 and "a=b" not in plan
    assert json.loads(plan)["git_check"] == {"commit": head, "changes": 0}
    for host in [*hosts, ["--provider", "local"]]:
        out, err = invoke("run", *host, *flags, "--", "python3", "-c", show)
        assert json.loads(out) == expected and not err
        out, _ = invoke("run", *host, *flags, "--python", "-", data=show.encode())
        assert json.loads(out) == expected
        (root / "job.sh").write_text('cat; printf "%s|%s" "$MODE" "$1"')
        out, _ = invoke("run", *host, *flags, "--stdin", "-", "--script", root / "job.sh", "--", "arg",
                        data=b"in:")
        assert out == "in:a=b|arg", out
        out, _ = invoke("run", *host, *flags, "--file", "app.py", "--", "python3", "-c", show)
        assert json.loads(out) == expected
    job, _ = invoke("submit", "-w", "vm", *flags, "--", "python3", "-c", show)
    assert json.loads(invoke("wait", job.strip())[0]) == expected
    (root / "batch.json").write_text(json.dumps([["-w", "vm", *flags, "--", "sh", "-c", 'test "$MODE" = a=b']]))
    invoke("batch", root / "batch.json")
    assert not any(b"a=b" in p.read_bytes() for p in (root / "state").rglob("meta.json"))

    noisy = ["--", "sh", "-c", "echo out; printf diag >&2; exit 3"]
    for host in hosts:
        assert invoke("run", *host, "--check-git", "--require-complete", *noisy, code=3) == ("out\n", "diag")

    (local / "app.py").write_text("x = 2\n")
    (local / "new_test.py").write_text("")
    for host in hosts:
        out, err = invoke("run", *host, "--cwd", ".", "--check-git", "--require-complete", *noisy, code=3)
        warning, _, rest = err.partition("\n")
        assert out == "out\n" and rest == "diag", err
        assert f"both checkouts are on commit {head} but 2 uncommitted local changes" in warning
    out, err = invoke("run", "-w", "vm", "--capture", "128", "--check-git", "--",
                      "sh", "-c", "printf '%0200d' 0 >&2")
    assert "uncommitted" in err and err.endswith("\n" + "0" * 99), err
    out, err = invoke("run", "-w", "vm", "--check-git", "--brief", "--", "true")
    assert "uncommitted" in err and "stratopass-git" not in invoke("logs", out.split()[0])[1]
    job = invoke("submit", "-w", "vm", "--check-git", "--", "true")[0].strip()
    assert "uncommitted" in invoke("wait", job, "--brief")[1]
    check = json.loads(invoke("status", job, "--json")[0])["git_check"]
    assert check["remote_commit"] == head and check["changes"] == 2 and "uncommitted" in check["warning"]
    job = json.loads(invoke("run", *hosts[2], "--check-git", "--json", "--", "true", code=125, LOSE="1")[0])["id"]
    assert "uncommitted" in invoke("collect", job, root / "receipt")[1]

    git(local, "commit", "-qam", "two")
    (local / "new_test.py").unlink()
    newer = git(local, "rev-parse", "HEAD")[:12]
    for host in hosts:
        err = invoke("run", *host, "--check-git", "--", "true")[1]
        assert f"on commit {head} but the local checkout is on {newer}\n" in err, err
        err = invoke("run", *host, "--cwd", plain, "--check-git", "--", "true")[1]
        assert "could not read the commit" in err, err
