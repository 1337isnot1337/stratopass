"""Compare terminal bytes for one noisy local command. No cloud account is used."""
import argparse
import json
import os
from pathlib import Path
import resource
from statistics import median
import subprocess
import sys
import tempfile
import time


def child_cpu():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def measure(cli, options, code):
    # Include bytes a text-only replay would lose. No data comes from the user's history.
    count = 512 * 1024
    streams = (b"out\0" * (count // 4), b"err\xff" * (count // 4))
    script = (f"import sys; sys.stdout.buffer.write(b'out\\0' * {count // 4}); "
              f"sys.stderr.buffer.write(b'err\\xff' * {count // 4}); sys.exit({code})")
    with tempfile.TemporaryDirectory() as tmp:
        state = Path(tmp) / "state"
        env = dict(PATH=os.defpath, HOME=tmp, STRATO_STATE=str(state),
                   STRATO_CONFIG=str(Path(tmp) / "config.json"))

        def call(*args):
            result = subprocess.run([cli, *args], cwd=tmp, env=env, capture_output=True,
                                    stdin=subprocess.DEVNULL, timeout=15)
            if result.returncode != code:
                raise AssertionError((result.returncode, result.stderr[:160]))
            return result.stdout, result.stderr

        cpu = child_cpu()
        start = time.perf_counter()
        response = call("run", *options, "--provider", "local", "--",
                        sys.executable, "-I", "-S", "-c", script)
        elapsed = time.perf_counter() - start
        cpu = child_cpu() - cpu

        [job] = (state / "jobs").iterdir()
        status = "failed" if code else "done"
        assert len(job.name) == 16
        if not options:
            assert response == streams
        elif options == ["--json"]:
            data = json.loads(response[0])
            assert not response[1] and (data["id"], data["state"], data["exit"]) == (job.name, status, code)
        else:
            assert response == (f"{job.name}\t{status}\t{code}\n".encode(), b"")
        assert call("result", job.name, "--require-complete") == streams
        return sum(map(len, response)), elapsed * 1000, cpu * 1000


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    modes = {"raw": (args.baseline, []), "metadata": (args.baseline, ["--json"]),
             "brief": (args.candidate, ["--brief"])}
    results = {mode: [] for mode in modes}
    codes = [0, 23, 125]
    for i, code in enumerate(codes):
        order = list(modes)
        for mode in order[i:] + order[:i]:
            binary, flags = modes[mode]
            results[mode].append(measure(binary.resolve(strict=True), flags, code))

    summary = {"exit_codes": codes, "log_bytes": 1048576, "verified_replays": len(codes) * len(modes)}
    for mode, rows in results.items():
        sizes, elapsed, cpu = zip(*rows)
        summary[mode] = {"terminal_bytes": sizes, "median_wall_ms": round(median(elapsed), 3),
                         "median_cpu_ms": round(median(cpu), 3)}
    assert summary["brief"]["terminal_bytes"] == (24, 27, 28)
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
