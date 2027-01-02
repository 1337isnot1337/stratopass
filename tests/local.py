"""Offline CLI checks for the explicit local provider."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


cli = Path(sys.argv[1]).resolve()


def check(argv, code, state, *, options=(), script=None, stdin=None, stdout=b"", stderr=b""):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        store = root / "state"
        env = dict(os.environ, HOME=tmp, STRATO_STATE=str(store))
        args = [cli, "run", "--provider", "local", *options]
        if script is not None:
            (root / "work dir").mkdir()
            (root / "my script").write_text(script)
            args.extend(["--script", "my script", "--cwd", "work dir"])

        result = subprocess.run([*args, "--", *argv], cwd=root, env=env,
                                input=stdin, capture_output=True, timeout=10)
        assert result.returncode == code, result
        listing = subprocess.run([cli, "list", "--json"], cwd=root, env=env,
                                 capture_output=True, check=True, timeout=5)
        [job] = json.loads(listing.stdout)
        assert job["state"] == state, job
        [out] = store.rglob("stdout")
        assert out.read_bytes() == stdout, result
        assert out.with_name("stderr").read_bytes() == stderr, result


for code in (7, 124, 130):
    check([sys.executable, "-c", f"raise SystemExit({code})"], code, "failed")

args = ["", "two words", "$HOME", "$(echo expanded)", "*", "a'b", "a\nb", "--provider"]
check([sys.executable, "-c", r"""
import os, sys
sys.stdout.buffer.write(b"\0".join(map(os.fsencode, sys.argv[1:])))
sys.stderr.buffer.write(b"err\0" * 4096)
""", *args], 0, "done", stdout=b"\0".join(map(os.fsencode, args)), stderr=b"err\0" * 4096)

check(["", "a b", "$HOME"], 0, "done", script=r"""
printf '<%s>' "$@"
printf '%s' "${PWD##*/}" >&2
""", stdout=b"<><a b><$HOME>", stderr=b"work dir")

# The CLI consumes the pipe. The script's first command must see EOF.
check(["two words", "", "$HOME"], 0, "done", options=["--script", "-"],
      stdin='cat\nprintf "café\r\n"\nprintf "<%s>" "$@"\n'.encode(),
      stdout="café\r\n<two words><><$HOME>".encode())

# A symlink loop fails in posix_spawn, before anything runs.
with tempfile.TemporaryDirectory() as tmp:
    loop = Path(tmp) / "loop"
    loop.symlink_to(loop)
    result = subprocess.run([cli, "run", "--provider", "local", "--", loop], capture_output=True,
                            env=dict(os.environ, HOME=tmp, STRATO_STATE=tmp + "/state"), timeout=10)
    assert result.returncode == 126 and b"cannot execute" in result.stderr, result

check(["/bin/sleep", "5"], 124, "failed", options=["--timeout", "1"])

# Signal cancellation from inside the job so the marker cannot race startup.
check([sys.executable, "-c", """
import os, time
from pathlib import Path
[out] = Path(os.environ["STRATO_STATE"]).rglob("stdout")
out.with_name("cancel").touch()
time.sleep(5)
"""], 130, "cancelled")
