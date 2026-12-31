"""Count visible Codex agent request bytes and tokens offline.

Requires tiktoken with o200k_base already cached. Each argv_N case passes N
one-byte arguments after the executable. No generated packet is executed.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

import tiktoken


def cases(root):
    yield "shell_hello", ["--", "/bin/sh", "-c", r"printf 'hello\n'"]
    for n in (0, 1, 10, 100):
        yield f"argv_{n}", ["--", "/bin/echo", *(str(i % 10) for i in range(n))]
    # 64 lines of 16 bytes each.
    (root / "sample.sh").write_bytes(b"".join(b"printf '%04d\\n'\n" % i for i in range(64)))
    yield "script_1kib", ["--script", "sample.sh"]


def measure(binary):
    # tiktoken calls read_file on a cache miss. Never fetch a vocabulary here.
    with patch("tiktoken.load.read_file", side_effect=SystemExit("Cache o200k_base before running offline")):
        enc = tiktoken.get_encoding("o200k_base")
    results = {}
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fake = root / "codex"
        fake.write_text(f"#!{sys.executable} -I\n"
                        "import pathlib, sys\n"
                        "pathlib.Path(__file__).with_name('prompt').write_bytes(sys.stdin.buffer.read())\n")
        fake.chmod(0o700)
        env = dict(PATH=tmp, HOME=tmp, STRATO_STATE=str(root / "state"))
        command = [binary, "run", "--provider", "codex-agent", "--json", "--timeout", "120", "--tail", "512"]
        capture = root / "prompt"
        for name, args in cases(root):
            result = subprocess.run(command + args, cwd=root, env=env, stdin=subprocess.DEVNULL,
                                    capture_output=True, timeout=10)
            job = json.loads(result.stdout)
            request = capture.read_bytes()
            capture.unlink()
            nonce = job["id"].encode()
            if job["state"] != "unknown" or not nonce or nonce not in request:
                raise RuntimeError(f"Unexpected Codex capture for {name}")
            request = request.replace(nonce, b"0123456789abcdef")
            results[name] = {"request_bytes": len(request),
                             "request_tokens": len(enc.encode_ordinary(request.decode()))}
    return {"encoding": enc.name, "cases": results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    print(json.dumps(measure(parser.parse_args().binary.resolve())))
