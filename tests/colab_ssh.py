"""Exercise Colab's existing-session command mode with an offline transport."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile


cli = Path(sys.argv[1]).resolve()
fake = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
from pathlib import Path

root = Path.home()
with (root / "calls").open("a") as calls:
    print(json.dumps(sys.argv[1:]), file=calls)
assert sys.argv[1:] == ["ssh", "-s", "bench-1", "--", "python3", "-I", "-B", "-"]
assert not sys.stdin.isatty() and not sys.stdout.isatty()
mode = os.environ["CASE"]
if mode == "missing":
    print("[colab] session 'bench-1' not found. Run `colab sessions` to list active sessions.",
          file=sys.stderr)
    sys.exit(2)
if mode == "lost":
    sys.exit(255)
output = subprocess.check_output(sys.argv[5:], cwd=root / "content", timeout=6)
if mode == "wrong-job":
    data = json.loads(output)
    data["job"] = "unrelated"
    output = json.dumps(data).encode()
sys.stdout.buffer.write(output)
if mode == "late-failure":
    sys.exit(255)
'''


def check(mode, state=None, code=None):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        store = root / "state"
        (root / "content" / "work dir").mkdir(parents=True)
        (root / "python3").symlink_to(sys.executable)
        (root / "colab").write_text(fake)
        (root / "colab").chmod(0o700)
        env = dict(HOME=tmp, STRATO_STATE=str(store), PATH=tmp, CASE=mode)
        args = [cli, "run", "--provider", "colab-ssh", "--cwd", "work dir", "--tail", "8"]
        if mode != "unnamed":
            args += ["-w", "--rm" if mode == "invalid" else "bench-1"]
        source = None
        if mode == "script":
            # Larger than the OS per-argument limit. The transport must stream it.
            (root / "test.sh").write_text("#" + "x" * 150000 + '\nprintf "%s" "$1"\n')
            args += ["--script", "test.sh", "--", "$HOME *"]
        elif mode == "python":
            args += ["--python", "-", "--", "", "$HOME *", "--rm", "it's\nliteral"]
            source = br"""import sys
if sys.argv[1:] != ["", "$HOME *", "--rm", "it's\nliteral"] or sys.stdin.buffer.read(1) != b"":
    sys.exit(91)
sys.stdout.write(sys.argv[2])
"""
        else:
            args += ["--", "python3", "-c", r"""
import os, sys
assert os.path.basename(os.getcwd()) == 'work dir'
assert sys.argv[1:] == ['', '$HOME', 'two words', '--rm', "it's\nliteral"]
sys.stdout.buffer.write(b'abc1234567\x00')
sys.stderr.buffer.write(b'err\xff')
sys.exit(255)
""", "", "$HOME", "two words", "--rm", "it's\nliteral"]
        result = subprocess.run(args, input=source, env=env, cwd=root, capture_output=True, timeout=12)
        calls = root / "calls"
        if state is None:
            assert result.returncode and not calls.exists(), (mode, result)
            return
        assert len(calls.read_text().splitlines()) == 1, mode
        listing = subprocess.run([cli, "list", "--json"], env=env, cwd=root,
                                 capture_output=True, timeout=5, check=True)
        [job] = json.loads(listing.stdout)
        assert job["state"] == state and job.get("exit") == code, (mode, result, job)
        if code is None:
            assert result.returncode and not list(store.rglob("receipt.json")), mode
            return
        assert result.returncode == code, (mode, result)
        [receipt] = store.rglob("receipt.json")
        out, err = receipt.with_name("stdout"), receipt.with_name("stderr")
        if mode in ("script", "python"):
            assert out.read_bytes() == b"$HOME *" and not err.read_bytes()
        else:
            assert out.read_bytes() == b"1234567\x00" and err.read_bytes() == b"err\xff"
            assert json.loads(receipt.read_text())["stdout_dropped"] == 3


check("unnamed")
check("invalid")
check("missing", "blocked")
check("lost", "unknown")
check("wrong-job", "unknown")
check("normal", "failed", 255)
check("late-failure", "failed", 255)
check("script", "done", 0)
check("python", "done", 0)
