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


# Fixed workload with a mix of code and records, independent of the checkout.
LATENCY_REPORT = b"""set -eu
python3 -I - <<'PY'
from collections import Counter
from statistics import median

requests = [
    ("GET /health", 200, 3),
    ("POST /orders", 201, 148),
    ("GET /catalog?q=chair", 200, 42),
    ("PATCH /accounts/81", 403, 12),
    ("POST /orders", 503, 2035),
    ("GET /invoices/7", 502, 689),
    ("DELETE /sessions/current", 204, 17),
]
latencies = [ms for _, status, ms in requests if status < 400]
failures = Counter(route for route, status, _ in requests if status >= 500)
print("Median successful request (ms):", median(latencies))
for route, count in failures.most_common():
    print(route, count)
PY
"""


def cases(root):
    yield "shell_hello", ["--", "/bin/sh", "-c", r"printf 'hello\n'"]
    for n in (0, 1, 10, 100):
        yield f"argv_{n}", ["--", "/bin/echo", *(str(i % 10) for i in range(n))]
    # 64 lines of 16 bytes each.
    (root / "sample.sh").write_bytes(b"".join(b"printf '%04d\\n'\n" % i for i in range(64)))
    yield "script_1kib", ["--script", "sample.sh"]
    (root / "latency.sh").write_bytes(LATENCY_REPORT)
    yield "script_latency", ["--script", "latency.sh"]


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
            if result.returncode != 125 or not capture.is_file():
                raise RuntimeError(f"Missing or unexpected Codex capture for {name}")
            job = json.loads(result.stdout)
            request = capture.read_bytes()
            capture.unlink()
            # Normalize only the quoted job ID. Count encoded inputs verbatim.
            _, marker, packet = request.partition(b"python3 -I - <<'PY'\n")
            nonce = json.dumps(job["id"]).encode()
            if (job["state"] != "unknown" or not marker or not packet.endswith(b"\nPY\n")
                    or packet.count(nonce) != 1):
                raise RuntimeError(f"Unexpected Codex capture for {name}")
            request = request.replace(nonce, b'"0123456789abcdef"')
            results[name] = {"request_bytes": len(request),
                             "request_tokens": len(enc.encode_ordinary(request.decode()))}
    return {"encoding": enc.name, "cases": results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    print(json.dumps(measure(parser.parse_args().binary.resolve())))
