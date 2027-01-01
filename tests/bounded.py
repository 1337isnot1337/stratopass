"""Exercise bounded SSH receipts offline with the real remote Python wrapper."""
from base64 import b64encode
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


cli = Path(sys.argv[1]).resolve()
gnu_timeout = shutil.which("timeout")
if not gnu_timeout:
    sys.exit("GNU timeout is required on PATH")

fake = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
from pathlib import Path

assert sys.argv[-2] == "build"
command = ["/bin/sh", "-c", sys.argv[-1]]
mode = os.environ["MODE"]
with open("calls", "a") as calls:
    print("ssh", file=calls)
if mode == "raw":
    os.execv(command[0], command)

if Path("private-input").is_file() or mode.startswith("inline-"):
    request = sys.stdin.buffer.read()
    Path("request").write_bytes(request)
    assert len(sys.argv[-1]) < 512 and "private-input" not in sys.argv[-1]
    if mode == "input-short":
        request = request[:-1]
    if mode == "inline-prefix":
        # Losing just the final print leaves valid Python that would start the program.
        request = b"".join(request.splitlines(keepends=True)[:-1])
        Path("prefix").write_bytes(request)
    if mode in ("input-extra", "inline-extra"):
        request += b"\n"
    result = subprocess.run(command, input=request, stdout=subprocess.PIPE, timeout=8)
    if result.returncode:
        sys.exit(result.returncode)
    reply = result.stdout
else:
    assert sys.argv[-1].startswith("exec python3 -I -S -c ")
    reply = subprocess.check_output(command, timeout=8)
Path("wire").write_bytes(reply)
if mode == "corrupt":
    receipt = json.loads(reply)
    receipt["stderr_sha256"] = "0" * 64
    reply = json.dumps(receipt).encode()
if mode == "truncated":
    # Even a valid JSON prefix cannot confirm a truncated transport response.
    reply = reply.ljust(4 * 1024 * 1024 + 1, b" ")
sys.stdout.buffer.write(reply)
if mode == "disconnect":
    sys.exit(255)
'''

# Cross a 64 KiB read boundary. The streams have different lengths and binary tails.
program = r'''
import sys
sys.stdout.buffer.write(bytes(range(256)) * 259 + b'\xff\0')
sys.stderr.buffer.write(b'err\0\x80!\r\n')
sys.exit(int(sys.argv[1]))
'''
streams = (bytes(range(256)) * 259 + b"\xff\0", b"err\0\x80!\r\n")


def check(provider, limit, code=0, mode="capture", *, payload=program, expected=streams, data=None):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        env = dict(HOME=tmp, PATH=tmp, STRATO_STATE=str(root / "state"), MODE=mode)
        (root / "python3").symlink_to(sys.executable)
        (root / "ssh").write_text(fake)
        (root / "ssh").chmod(0o700)
        if mode == "raw":
            (root / "timeout").symlink_to(Path(gnu_timeout).absolute())

        def invoke(*args):
            return subprocess.run([cli, *args], cwd=root, env=env, capture_output=True, timeout=12)

        option = "--tail" if mode == "raw" else "--capture"
        if data is not None:
            (root / "private-input").write_bytes(data)
        extra = ("--stdin", "private-input") if data is not None else ()
        run = invoke("run", "--provider", provider, "-w", "build", option, str(limit), *extra,
                     "--json", "--", "python3", "-I", "-c", payload, str(code))
        assert run.stdout, run
        assert (root / "calls").read_text().splitlines() == ["ssh"], run
        job = json.loads(run.stdout)
        query = invoke("status", job["id"], "--json")
        assert query.returncode == 0, query
        status = json.loads(query.stdout)
        assert (job["state"], job["exit"]) == (status["state"], status["exit"]), status
        assert status["tail"] == limit and status.get("capture", False) == (mode != "raw"), status
        logs = invoke("logs", job["id"])
        assert logs.returncode == 0, logs
        if mode == "raw":
            assert run.returncode == code and (logs.stdout, logs.stderr) == expected, job
            return

        if data is not None or mode.startswith("inline-"):
            request = (root / "request").read_bytes()
            if mode.startswith("input-"):
                assert request.endswith(data) and len(request) < len(data) + 4096
            elif data:
                assert not request.endswith(data)
            if mode == "inline-prefix":
                compile((root / "prefix").read_bytes(), "<prefix>", "exec")
            if mode not in ("input-ok", "capture"):
                assert run.returncode == 125 and status["state"] == "unknown" and status["exit"] is None
                assert not (root / "ran").exists() and not logs.stdout and not logs.stderr
                return
            assert (root / "ran").read_text() == "x"
        wire = json.loads((root / "wire").read_bytes())
        assert (wire["job"], wire["exit"]) == (job["id"], code), wire
        if mode in ("corrupt", "disconnect", "truncated"):
            assert run.returncode == 125 and status["state"] == "unknown" and status["exit"] is None, status
            assert not logs.stdout and not logs.stderr, logs
            return

        assert run.returncode == code and status["exit"] == code, status
        assert status["state"] == ("failed" if code else "done"), status
        for key, full in zip(("stdout", "stderr"), expected):
            tail = full[-limit:] if limit else b""
            assert wire[key] == b64encode(tail).decode("ascii"), key
            assert getattr(logs, key) == tail, key
            dropped = key + "_dropped"
            assert wire[dropped] == status[dropped] == len(full) - len(tail), status


with tempfile.TemporaryDirectory() as tmp:
    env = dict(HOME=tmp, PATH=tmp, STRATO_STATE=str(Path(tmp) / "state"))
    for provider in ("local", "claude", "codex-agent", "colab", "colab-ssh", "dock", "raft", "gemini"):
        args = [cli, "run", "--dry-run", "--provider", provider]
        if provider in ("colab-ssh", "dock", "raft", "gemini"):
            args += ["-w", "build"]
        for option, expected in (("--tail", 0), ("--capture", 125)):
            result = subprocess.run([*args, option, "1", "--", "true"], env=env, cwd=tmp,
                                    capture_output=True, timeout=5)
            assert result.returncode == expected, result
    for options in (["--capture", "1048577"], ["--capture", "1", "--tail", "1"]):
        result = subprocess.run([cli, "run", "--dry-run", "-w", "build", *options, "--", "true"],
                                env=env, cwd=tmp, capture_output=True, timeout=5)
        assert result.returncode == 125, result

check("ssh", 5, code=255)
check("codex", 0)
check("codex", 4097)
check("ssh", 5, mode="corrupt")
check("codex", 5, mode="disconnect")
check("ssh", 5, mode="truncated")

# A complete wrapper with missing or surplus stdin must not start the program.
reader = """
import hashlib, sys
with open('ran', 'a') as marker:
    marker.write('x')
sys.stdout.buffer.write(hashlib.sha256(sys.stdin.buffer.read()).digest())
"""
binary = hashlib.shake_256(b"private-input").digest(1024 * 1024)
for mode in ("input-ok", "input-short", "input-extra"):
    check("ssh", 32, mode=mode, payload=reader, data=binary,
          expected=(hashlib.sha256(binary).digest(), b""))
# Inline data requires the whole wrapper too, even for an empty file.
check("ssh", 32, mode="inline-prefix", payload=reader)
check("ssh", 32, mode="inline-prefix", payload=reader, data=b"\0")
check("codex", 32, mode="inline-extra", payload=reader, data=b"")
for size in (0, 512, 513):
    data = binary[:size]
    check("ssh", 32, payload=reader, data=data, expected=(hashlib.sha256(data).digest(), b""))
# Compressible input still fits in the ordinary self-contained wrapper.
repeated = b"x" * len(binary)
check("codex", 32, payload=reader, data=repeated, expected=(hashlib.sha256(repeated).digest(), b""))

# Zlib shrinks both mixed inputs, but only the second still saves bytes
# after Base64. A random prefix alone cannot decide whether to compress.
for cutoff, mode in ((896 * 1024, "input-ok"), (512 * 1024, "capture")):
    mixed = binary[:cutoff] + repeated[cutoff:]
    check("ssh", 32, mode=mode, payload=reader, data=mixed,
          expected=(hashlib.sha256(mixed).digest(), b""))
# Small inputs stay in the wrapper even when zlib cannot shrink them.
small = binary[:64 * 1024 - 1]
check("ssh", 32, payload=reader, data=small, expected=(hashlib.sha256(small).digest(), b""))

# Two distinct 1 MiB streams, both at the capture limit and one byte over it.
large = """
import sys
sys.stdout.buffer.write(bytes(range(256)) * 4096)
sys.stderr.buffer.write(bytes(range(255, -1, -1)) * 4096)
sys.exit(int(sys.argv[1]))
"""
block = bytes(range(256)) * 4096
both = (block, block[::-1])
check("ssh", 1048576, code=255, payload=large, expected=both)
check("codex", 1048575, payload=large, expected=both)
check("ssh", 0, mode="raw", payload=large, expected=both)
