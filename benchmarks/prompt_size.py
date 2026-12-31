"""Count visible Codex agent adapter tokens locally with tiktoken (optional).

First use can download the tokenizer vocabulary. This measures the request and the expected receipt for one fixed program.
It does not measure billing, server instructions, reasoning or tool traffic.
"""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import tiktoken


def sample(binary):
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        # Intercept the request with a local executable. No provider, login,
        # arbitrary program or command from a generated prompt is run here.
        fake = directory / "codex"
        fake.write_text(f"#!{sys.executable} -I\n"
                        "import pathlib, sys\n"
                        "pathlib.Path(__file__).with_name('prompt').write_bytes(sys.stdin.buffer.read())\n")
        fake.chmod(0o700)
        env = dict(PATH=tmp, HOME=tmp, STRATO_STATE=str(directory / "state"))
        result = subprocess.run(
            [binary, "run", "--provider", "codex-agent", "--json", "--timeout", "120",
             "--tail", "512", "--", "/bin/sh", "-c", r"printf 'hello\n'"],
            env=env, cwd=directory, capture_output=True, check=False, timeout=10)
        job = json.loads(result.stdout)
        assert job["state"] == "unknown"
        request = (directory / "prompt").read_text()
    # Normalize the nonce so successive measurements are directly comparable.
    nonce = "0123456789abcdef"
    request = request.replace(job["id"], nonce)
    result = {"job": nonce, "exit": 0}
    for name, buf in [("stdout", b"hello\n"), ("stderr", b"")]:
        result[name] = base64.b64encode(buf).decode()
        result[name + "_dropped"] = 0
        result[name + "_sha256"] = hashlib.sha256(buf).hexdigest()
    return request, json.dumps(result, separators=(",", ":"))


def count(request, receipt):
    enc = tiktoken.get_encoding("o200k_base")
    return {"encoding": enc.name, "request_bytes": len(request.encode()),
            "request_tokens": len(enc.encode_ordinary(request)),
            "receipt_tokens": len(enc.encode_ordinary(receipt))}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    args = parser.parse_args()
    print(json.dumps(count(*sample(args.binary.resolve()))))
