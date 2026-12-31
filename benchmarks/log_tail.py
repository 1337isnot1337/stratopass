"""Compare offline Linux log replay bytes for caller-side and CLI-side tails."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile


JOB = "0123456789abcdef"
TAIL = 512


def compare(baseline, candidate):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        job = root / "jobs" / JOB
        job.parent.mkdir(mode=0o700)
        job.mkdir(mode=0o700)
        env = dict(HOME=tmp, PATH=tmp, STRATO_STATE=tmp)
        meta = dict(id=JOB, provider="local", mode="local", state="done", exit=0)
        # Distinct binary endings include NULs, newlines and invalid UTF-8.
        suffix = bytes(range(256)) * 2
        files = {"meta.json": json.dumps(meta).encode(), "worker.lock": b"",
                 "stdout": suffix.rjust(8 * 1024 * 1024, b"O"),
                 "stderr": suffix[::-1].rjust(2 * 1024 * 1024, b"E")}
        for name, data in files.items():
            (job / name).write_bytes(data)
        before = {p.name: p.stat().st_ctime_ns for p in job.iterdir()}

        def replay(binary, *options):
            result = subprocess.run([binary, "logs", JOB, *options], cwd=root, env=env,
                                    stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
            if result.returncode:
                raise ValueError(f"logs exited with status {result.returncode}")
            if ({p.name: p.stat().st_ctime_ns for p in job.iterdir()} != before or
                    any((job / name).read_bytes() != data for name, data in files.items())):
                raise ValueError("log replay changed saved job files")
            return result.stdout, result.stderr

        full = replay(baseline)
        if full != (files["stdout"], files["stderr"]):
            raise ValueError("baseline did not replay both complete streams")
        expected = tuple(stream[-TAIL:] for stream in full)
        tail = replay(candidate, "--tail", str(TAIL))
        if tail != expected:
            raise ValueError("CLI tails differ from caller-side binary suffixes")

        def counts(out, err):
            return dict(stdout_bytes=len(out), stderr_bytes=len(err), replay_bytes=len(out) + len(err))

        return dict(tail_bytes_per_stream=TAIL, baseline=counts(*full), candidate=counts(*tail))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    report = compare(args.baseline.resolve(strict=True), args.candidate.resolve(strict=True))
    print(json.dumps(report, separators=(",", ":")))
