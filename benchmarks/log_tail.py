"""Compare offline Linux log replay bytes for caller-side and CLI-side tails."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile


JOB = "0123456789abcdef"
TAIL = 512


def log_blocks(size, fill, ending):
    # Reuse a single padding block for both fixture writes and replay checks.
    block = fill * 65536
    whole, rest = divmod(size - len(ending), len(block))
    return [block] * whole + [fill * rest + ending]


def matches(path, blocks):
    with path.open("rb") as stream:
        return all(stream.read(len(block)) == block for block in blocks) and not stream.read(1)


def caller_tail(path):
    with path.open("rb") as stream:
        stream.seek(-TAIL, 2)
        return stream.read(TAIL)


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
        files = {"meta.json": [json.dumps(meta).encode()], "worker.lock": [],
                 "stdout": log_blocks(8 * 1024 * 1024, b"O", suffix),
                 "stderr": log_blocks(2 * 1024 * 1024, b"E", suffix[::-1])}
        for name, blocks in files.items():
            with (job / name).open("wb") as stream:
                stream.writelines(blocks)
        before = {p.name: p.stat().st_ctime_ns for p in job.iterdir()}
        out, err = root / "out", root / "err"

        def replay(binary, *options, code=0):
            with out.open("wb") as stdout, err.open("wb") as stderr:
                result = subprocess.run([binary, "logs", JOB, *options], cwd=root, env=env,
                                        stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr, timeout=10)
            if result.returncode != code:
                raise ValueError(f"logs {options} exited with status {result.returncode}, expected {code}")
            if ({p.name: p.stat().st_ctime_ns for p in job.iterdir()} != before or
                    any(not matches(job / name, blocks) for name, blocks in files.items())):
                raise ValueError("log replay changed saved job files")
            nout, nerr = out.stat().st_size, err.stat().st_size
            return dict(stdout_bytes=nout, stderr_bytes=nerr, replay_bytes=nout + nerr)

        full = replay(baseline)
        if not matches(out, files["stdout"]) or not matches(err, files["stderr"]):
            raise ValueError("baseline did not replay both complete streams")
        expected_out, expected_err = caller_tail(out), caller_tail(err)
        tail = replay(candidate, "--tail", str(TAIL))
        if not matches(out, [expected_out]) or not matches(err, [expected_err]):
            raise ValueError("CLI tails differ from caller-side binary suffixes")

        if replay(candidate, "--tail", "0")["replay_bytes"] != 0:
            raise ValueError("zero tail replayed log bytes")
        rejected = replay(candidate, "--tail", "1048577", code=125)
        with err.open("rb") as stream:
            diagnostic = stream.readline(512)
        if (rejected["stdout_bytes"] or len(diagnostic) != rejected["stderr_bytes"] or
                not diagnostic.startswith(b"stratopass: ") or b"\0" in diagnostic):
            raise ValueError("oversized tail should emit only a short diagnostic")

        return dict(tail_bytes_per_stream=TAIL, baseline=full, candidate=tail)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    report = compare(args.baseline.resolve(strict=True), args.candidate.resolve(strict=True))
    print(json.dumps(report, separators=(",", ":")))
