"""Compare synchronous SSH script staging on Linux against v0.3.1.

Both CLIs read the same regular file. Only the local SSH stand-in receives
the script on stdin. It checks the bytes without executing the remote command.
Where procfs permits access, the CLI's wchar counter at stdin EOF reports
logical writes including metadata and excluding final job cleanup.
"""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile


SIZE = 1024 * 1024

# Observe the job while the CLI waits for SSH. Both versions remove any
# staged script before returning, so inspecting the finished job is too late.
SSH = r'''
import json, os, sys
from pathlib import Path

if sys.argv[-3:-1] != ["--", "synthetic"]:
    raise SystemExit("unexpected SSH destination")
expected = (Path(os.environ["HOME"]) / "payload.sh").read_bytes()
data = sys.stdin.buffer.read(len(expected) + 1)
if data != expected:
    raise SystemExit("SSH stdin differs from source")
job, = (Path(os.environ["STRATO_STATE"]) / "jobs").iterdir()
script = job / "script"
staged = 0
if script.exists():
    body = script.read_bytes()
    if body != expected:
        raise SystemExit("staged script differs from source")
    staged = len(body)
try:
    io = Path(f"/proc/{os.getppid()}/io").read_text()
    wchar = int(dict(line.split(": ") for line in io.splitlines())["wchar"])
except (FileNotFoundError, PermissionError):
    wchar = None
print(json.dumps(dict(stdin_bytes=len(data), staged_script_bytes=staged,
                      cli_wchar_at_eof=wchar)))
'''


def sample(binary, source, state):
    root = source.parent
    # Only the stand-in is on PATH, even if launching it fails.
    env = {"HOME": str(root), "PATH": ".", "STRATO_STATE": str(state)}
    args = [binary, "run", "--json", "--provider", "ssh", "-w", "synthetic",
            "--timeout", "20", "--script", source]
    result = subprocess.run(args, cwd=root, env=env, stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=30)
    if result.returncode or result.stderr:
        errors = [p.read_bytes()[:512] for p in state.glob("jobs/*/stderr")]
        raise ValueError(f"{binary} exited {result.returncode}: {result.stderr!r} {errors!r}")
    job = json.loads(result.stdout)
    if (job["provider"] != "ssh" or job["state"] != "done" or job["exit"] != 0
            or job["script"] is not True):
        raise ValueError(f"unexpected SSH script result from {binary}")
    metrics = json.loads((state / "jobs" / job["id"] / "stdout").read_bytes())
    if metrics["stdin_bytes"] != SIZE:
        raise ValueError(f"{binary} did not deliver the full 1 MiB script")
    return dict(binary=str(binary), **metrics)


def compare(baseline, candidate):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        ssh = root / "ssh"
        ssh.write_text(f"#!{sys.executable} -I\n" + SSH)
        ssh.chmod(0o700)
        source = root / "payload.sh"
        # Distinct blocks expose reordering as well as truncation.
        source.write_bytes(b"".join(f"# {i:04d}".encode().ljust(1023, b".") + b"\n"
                                    for i in range(SIZE // 1024)))
        old = sample(baseline, source, root / "baseline")
        new = sample(candidate, source, root / "candidate")
    if old["staged_script_bytes"] != SIZE or new["staged_script_bytes"] != 0:
        raise ValueError(f"expected only the baseline to stage the script: {old}, {new}")
    before, after = old["cli_wchar_at_eof"], new["cli_wchar_at_eof"]
    return dict(synthetic=True, baseline=old, candidate=new,
                staged_script_bytes_saved=old["staged_script_bytes"] - new["staged_script_bytes"],
                cli_wchar_saved=None if None in (before, after) else before - after)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    print(json.dumps(compare(args.baseline.resolve(strict=True), args.candidate.resolve(strict=True)),
                     separators=(",", ":")))
