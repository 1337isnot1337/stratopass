"""Exercise --python with files and piped source through the local POSIX CLI."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile


cli = Path(sys.argv[1]).resolve(strict=True)
body = rb"""
import os, sys
if sys.stdin.buffer.read():
    raise SystemExit(99)
sys.stdout.buffer.write(b"\0".join(map(os.fsencode, [os.getcwd(), *sys.argv[1:]])))
sys.stderr.buffer.write(b"error\0\xff\n")
raise SystemExit(int(sys.argv[-1]))
"""
args = ["-c", "", "two words", "$HOME", "$(printf unsafe > injected)", "*",
        "a'b", 'a"b', "line\nbreak", "--python", "--json", "--"]

with tempfile.TemporaryDirectory(prefix="stratopass python ") as tmp:
    root = Path(tmp).resolve()
    (root / "python3").symlink_to(sys.executable)
    env = {key: os.environ[key] for key in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH") if key in os.environ}
    env.update(HOME=str(root), PATH=str(root), STRATO_STATE=str(root / "state"))
    work = root / "work dir"
    work.mkdir()
    source = root / "input's script.py"
    source.write_bytes(body)

    def invoke(*argv, code=0, data=b""):
        result = subprocess.run([cli, *argv], cwd=root, env=env, input=data,
                                capture_output=True, timeout=10)
        assert result.returncode == code, result
        return result.stdout, result.stderr

    for path, data, code in ((source.name, b"must not reach Python", 0), ("-", body, 23)):
        argv = [*args, str(code)]
        options = ["--provider", "local", "--cwd", work.name, "--python", path, "--", *argv]
        expected = b"\0".join(map(os.fsencode, [work, *argv])), b"error\0\xff\n"
        direct = invoke("run", *options, code=code, data=data)
        assert direct == expected, (path, direct)
        job, err = invoke("submit", *options, data=data)
        assert job.strip() and not err, (job, err)
        replay = invoke("wait", job.decode("ascii").strip(), code=code)
        assert replay == expected, (path, replay)
        assert not (work / "injected").exists() and not (root / "injected").exists()
