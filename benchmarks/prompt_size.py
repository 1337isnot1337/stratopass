"""Count visible Codex agent adapter tokens locally with tiktoken (optional).

First use can download the tokenizer vocabulary. The default sample measures
the hello request and expected receipt. Use --extended to compare repetitive
and deterministic random ASCII arguments at four per-stream output limits.
When supported, it also measures a short JSON --stdin job and compares
--python FILE, --python - and python3 -c.
Use --python-only to skip the output matrix. Counts exclude server instructions,
reasoning and tool traffic and cannot establish billed usage.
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


LEGACY_STREAMS = (("stdout", "stdout_dropped"), ("stderr", "stderr_dropped"))
COMPACT_STREAMS = (("o", "od"), ("e", "ed"))


def sample(binary, argv=("/bin/sh", "-c", r"printf 'hello\n'"), stdout=b"hello\n", stderr=b"", tail=512,
           *, python_stdin=None, python_file=None, stdin_data=None):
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
        options = ["--python", "-"] if python_stdin is not None else []
        if python_file is not None:
            if python_stdin is not None:
                raise ValueError("Choose one Python input method")
            script = directory / "hello.py"
            script.write_bytes(python_file)
            options = ["--python", script]
        if stdin_data is not None:
            data_file = directory / "input"
            data_file.write_bytes(stdin_data)
            options.extend(["--stdin", data_file])
        result = subprocess.run(
            [binary, "run", "--provider", "codex-agent", "--json", "--timeout", "120",
             "--tail", str(tail), *options, "--", *argv],
            env=env, cwd=directory, input=python_stdin, capture_output=True, timeout=10,
            stdin=subprocess.DEVNULL if python_stdin is None else None)
        if not result.stdout:
            raise RuntimeError("CLI rejected the sample before producing any job metadata")
        job = json.loads(result.stdout)
        if result.returncode != 125 or job["state"] != "unknown":
            raise RuntimeError("Unexpected Codex capture result")
        if job["tail"] != tail or job["argc"] != len(argv):
            raise RuntimeError("Captured job metadata does not match the sample")
        if (python_file is not None or python_stdin is not None) and not job.get("python_script"):
            raise RuntimeError("Expected a Python script job")
        request = (directory / "prompt").read_text()
    # Normalize only the quoted job ID, leaving encoded input untouched.
    nonce = "0123456789abcdef"
    marker = json.dumps(job["id"])
    if request.count(marker) != 1:
        raise RuntimeError("Expected one job ID in the captured request")
    request = request.replace(marker, json.dumps(nonce))
    # Identify the packet format without executing the captured source.
    compact = "r['h']=" in request
    streams = COMPACT_STREAMS if compact else LEGACY_STREAMS
    result = {"job": nonce, "exit": 0}
    for (name, dropped), data in zip(streams, (stdout, stderr)):
        buf = data[-tail:] if tail else b""
        result[name] = base64.b64encode(buf).decode()
        result[dropped] = len(data) - len(buf)
        if not compact:
            result[name + "_sha256"] = hashlib.sha256(buf).hexdigest()
    if compact:
        payload = "\n".join(str(result[k]) for k in ("job", "exit", "o", "od", "e", "ed"))
        result["h"] = base64.b64encode(hashlib.sha256(payload.encode("ascii")).digest()).decode()
    return request, json.dumps(result, separators=(",", ":"))


def count(request, receipt):
    enc = tiktoken.get_encoding("o200k_base")
    return {"encoding": enc.name, "request_bytes": len(request.encode()),
            "request_tokens": len(enc.encode_ordinary(request)),
            "receipt_tokens": len(enc.encode_ordinary(receipt))}


def output_cases(binary):
    # Codex requires readable UTF-8 arguments. Keep each stream exactly 4096 bytes.
    size = 4096
    random = base64.b64encode(hashlib.shake_256(b"stratopass-prompt-v2").digest(3 * size // 2))
    cases = {}
    for name, out, err in (("repeated", b"A" * size, b"B" * size),
                           ("random_ascii", random[:size], random[size:])):
        argv = ["/bin/sh", "-c", 'printf %s "$1"; printf %s "$2" >&2', "sh", out, err]
        for tail in (0, 64, 512, size):
            request, receipt = sample(binary, argv, out, err, tail)
            fields = json.loads(receipt)
            streams = COMPACT_STREAMS if "h" in fields else LEGACY_STREAMS
            for (key, dropped), data in zip(streams, (out, err)):
                retained = base64.b64decode(fields[key], validate=True)
                if retained != data[size - tail:] or fields[dropped] != size - tail:
                    raise RuntimeError(f"Receipt disagrees with {name} tail {tail} for {key}")
            cases[f"{name}_tail_{tail}"] = {
                **count(request, receipt),
                "argv_compressed": "a=__import__('zlib').decompress(" in request,
                "receipt_bytes": len(receipt.encode()),
                "retained_bytes_per_stream": tail,
                "dropped_bytes_per_stream": size - tail,
            }
    return cases


def extended(binary, *, python_only=False):
    report = {} if python_only else {"cases": output_cases(binary)}
    # Keep the original eight cases usable with releases predating --python.
    usage = subprocess.check_output([binary, "--help"], env={}, stdin=subprocess.DEVNULL, timeout=10)
    if not python_only and b"--stdin" in usage.split():
        data = b'{"job":"build","target":"linux","flags":["-O2","-g"],"jobs":4}\n'
        report["stdin_json"] = count(*sample(binary, ("/bin/cat",), stdout=data, stdin_data=data))
    if b"--python" in usage.split():
        source = b"print('hello')"
        file_sample = sample(binary, (), python_file=source)
        if file_sample != sample(binary, (), python_stdin=source):
            raise RuntimeError("File and stdin produced different normalized Python samples")
        script_counts = count(*file_sample)
        report["python_hello"] = {
            "python3_c": count(*sample(binary, ("python3", "-c", source))),
            "python_file": script_counts,
            "python_stdin": script_counts,
        }
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--extended", action="store_true",
                      help="measure output limits, JSON stdin and Python input methods when supported")
    mode.add_argument("--python-only", action="store_true",
                      help="compare Python input methods without running the output matrix")
    args = parser.parse_args()
    binary = args.binary.resolve()
    if args.extended or args.python_only:
        report = extended(binary, python_only=args.python_only)
        if not report:
            parser.error("--python-only requires a binary with --python support")
    else:
        report = count(*sample(binary))
    print(json.dumps(report))
