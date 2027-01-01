"""Run the real capture wrapper through an offline SSH stand-in."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


cli = Path(sys.argv[1]).resolve(strict=True)
strict = "--require-complete"
with tempfile.TemporaryDirectory(prefix="stratopass strict ") as tmp:
    root = Path(tmp).resolve()
    calls = root / "calls"
    ssh = root / "ssh"
    ssh.write_text("""#!/bin/sh
set -eu
while [ "$#" -gt 3 ]; do shift; done
[ "$1" = -- ] && [ "$2" = offline ] || exit 91
printf x >> "$HOME/calls"
exec /bin/sh -c "$3"
""")
    ssh.chmod(0o700)
    (root / "python3").symlink_to(sys.executable)
    state = root / "state"
    env = {k: os.environ[k] for k in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH") if k in os.environ}
    env.update(HOME=str(root), STRATO_STATE=str(state), PATH=str(root))

    def call(*args, code=0):
        p = subprocess.run([cli, *args], env=env, cwd=root, stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=10)
        assert p.returncode == code, (args[:4], p.returncode, p.stderr[:200])
        return p.stdout, p.stderr

    def capture(options, limit, sizes, code=0):
        # A whole report can end in a valid-looking but incomplete suffix.
        program = (f"import sys; sys.stdout.buffer.write(b'x' * {sizes[0]}); "
                   f"sys.stderr.buffer.write(b'y' * {sizes[1]}); sys.exit({code})")
        return call("run", "--provider", "codex", "-w", "offline", "--capture", str(limit),
                    *options, "--", "python3", "-c", program,
                    code=125 if strict in options and max(sizes) > limit else code)

    # Ordinary raw output remains available to callers that requested a tail.
    assert capture([], 4096, (15076, 0)) == (b"x" * 4096, b"")
    for limit, sizes, code in ((4096, (15076, 0), 0), (8, (8, 9), 23), (0, (1, 1), 0)):
        out, err = capture([strict], limit, sizes, code)
        assert not out and b"complete job output unavailable" in err and b"Do not resubmit" in err, err
        job = err.partition(b"stratopass status ")[2].split()[0].decode()
        record = json.loads(call("status", job, "--json")[0])
        assert record["exit"] == code and record["state"] == ("failed" if code else "done")
        dropped = tuple(max(0, n - limit) for n in sizes)
        assert (record["stdout_dropped"], record["stderr_dropped"]) == dropped
        expected = f"dropped {dropped[0]} stdout bytes and {dropped[1]} stderr bytes".encode()
        assert expected in err
        for action in ("wait", "result"):
            raw, message = call(action, job, strict, code=125)
            assert not raw and expected in message and b"y" * 8 not in message
        assert call("logs", job) == (b"x" * min(limit, sizes[0]), b"y" * min(limit, sizes[1]))
    assert capture([strict], 8, (8, 8), 23) == (b"x" * 8, b"y" * 8)
    assert capture([strict], 0, (0, 0)) == (b"", b"")
    assert calls.read_bytes() == b"x" * 6

    # An immediate wait must check a detached job before replay. A change to
    # stderr should also keep the original stdout out of the pipe.
    line, err = call("submit", "-w", "offline", "--capture", "8", "--", "python3", "-c",
                     "import sys; print('out'); print('err', file=sys.stderr)")
    job = line.strip().decode()
    assert not err and call("wait", job, strict) == (b"out\n", b"err\n")
    (state / "jobs" / job / "stderr").write_bytes(b"bad\n")
    out, err = call("wait", job, strict, code=125)
    assert not out and b"do not match" in err and b"bad" not in err
    assert calls.read_bytes() == b"x" * 7
