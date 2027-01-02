"""Exercise bounded SSH receipts offline with the real remote Python wrapper."""
from base64 import b64decode, b64encode
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zlib


cli = Path(sys.argv[1]).resolve()
gnu_timeout = shutil.which("timeout")
if not gnu_timeout:
    sys.exit("GNU timeout is required on PATH")

fake = r'''#!/usr/bin/env python3
import json, os, re, subprocess, sys
from pathlib import Path

assert sys.argv[-2] == "build"
command = ["/bin/sh", "-c", sys.argv[-1]]
mode = os.environ["MODE"]
with open("calls", "a") as calls:
    print("ssh", file=calls)
if mode == "raw":
    os.execv(command[0], command)

if Path("private-input").is_file() or mode.startswith("wrapper-"):
    request = sys.stdin.buffer.read()
    n, m = map(int, re.search(r"\nn,m=(\d+),(\d+)\n", sys.argv[-1]).groups())
    assert len(request) == n + m and 0 < n < 4096
    Path("input").write_bytes(request[n:])
    assert len(sys.argv[-1]) < 512 and "private-input" not in sys.argv[-1]
    if mode == "input-short":
        request = request[:-1]
    if mode == "wrapper-prefix":
        # Losing just the final print leaves valid Python that would start the program.
        request = b"".join(request[:n].splitlines(keepends=True)[:-1])
        Path("prefix").write_bytes(request)
    if mode in ("input-extra", "wrapper-extra"):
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


def check(provider, limit, code=0, mode="capture", *, payload=program, expected=streams,
          data=None, compressed=False):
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

        if data is not None or mode.startswith("wrapper-"):
            suffix = (root / "input").read_bytes()
            if compressed:
                assert len(suffix) < len(data) * 3 // 4 and zlib.decompress(suffix) == data
            else:
                assert suffix == (data or b"")
            if mode == "wrapper-prefix":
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
            if limit >= 8192 and len(tail) >= 1024:
                packed = b64decode(wire[key + "_zlib"], validate=True)
                assert key not in wire and len(packed) + 128 < len(tail), key
                assert zlib.decompress(packed) == tail, key
            else:
                assert key + "_zlib" not in wire, key
                assert wire[key] == b64encode(tail).decode("ascii"), key
            assert wire[key + "_sha256"] == hashlib.sha256(tail).hexdigest(), key
            assert getattr(logs, key) == tail, key
            dropped = key + "_dropped"
            assert wire[dropped] == status[dropped] == len(full) - len(tail), status


with tempfile.TemporaryDirectory() as tmp:
    env = dict(HOME=tmp, PATH=tmp, STRATO_STATE=str(Path(tmp) / "state"))
    for provider in ("local", "claude", "codex-agent", "grok", "colab", "colab-ssh", "dock", "raft", "gemini"):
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
check("ssh", 8191)
check("codex", 8192)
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
# A shortened wrapper must not run, even for a missing or empty input.
check("ssh", 32, mode="wrapper-prefix", payload=reader)
check("ssh", 32, mode="wrapper-prefix", payload=reader, data=b"\0")
check("codex", 32, mode="wrapper-extra", payload=reader, data=b"")
for size in (0, 512, 513):
    data = binary[:size]
    check("ssh", 32, payload=reader, data=data, expected=(hashlib.sha256(data).digest(), b""))
# Both the full compressed stream and its declared length must arrive.
repeated = b"x" * len(binary)
for mode in ("input-ok", "input-short", "input-extra"):
    check("codex", 32, mode=mode, payload=reader, data=repeated, compressed=True,
          expected=(hashlib.sha256(repeated).digest(), b""))

# The two inputs have the same random prefix. Only the second compresses
# enough to fit the buffer reserved for large uploads.
for cutoff, compressed in ((896 * 1024, False), (512 * 1024, True)):
    mixed = binary[:cutoff] + repeated[cutoff:]
    check("ssh", 32, payload=reader, data=mixed, compressed=compressed,
          expected=(hashlib.sha256(mixed).digest(), b""))
# A small binary input can travel unencoded too.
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
