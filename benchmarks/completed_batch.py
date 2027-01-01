"""Run completed batches on Linux using an offline Raft stand-in.

The stand-in runs the exact shell command. Check every job and saved digest.
Report wall time, full process-tree CPU and CPU for the single CLI worker.
No VM, account, credentials or provider CLI are needed.
"""
from hashlib import sha256
import json
import os
from pathlib import Path
import runpy
from statistics import median
import subprocess
import sys
import tempfile
import time


HERE = Path(__file__).resolve().parent
ROWS = 16
SAMPLES = 3
BOX = "build:" + "ab" * 16
PROVIDER = r"""#!/bin/sh
set -eu
if [ "$1" = info ]; then
    printf '{"box":"%s","provider":"cloudssh","phase":"ready","health":{"status":"reachable"}}\n' "$2"
    exit 0
fi
[ "$#:$1:$3:$4:$5" = '6:exec:--:sh:-c' ]
printf x >>"$HOME/dispatches"
exec /bin/sh -c "$6"
"""
COMPILE = """import hashlib,sys
from pathlib import Path
files=sorted(Path('.').glob('*.py'))
index=int(sys.argv[1])
compile(files[index].read_bytes(), str(files[index]), 'exec')
print(index,hashlib.sha256(b''.join(f.read_bytes() for f in files)).hexdigest())"""
READ = "import hashlib,sys;print(sys.argv[1],hashlib.sha256(sys.stdin.buffer.read()).hexdigest())"


def fixture(root, kind):
    if kind == "modules":
        # Reuse one project snapshot across rows. Compile a different module each time.
        inputs = sorted(path for path in HERE.glob("*.py") if path.name != Path(__file__).name)[:30]
        assert len(inputs) == 30
        data = bytearray()
        options = []
        for path in inputs:
            source = path.read_bytes()
            (root / path.name).write_bytes(source)
            data.extend(source)
            options.extend(("--file", path.name))
        command = COMPILE
    else:
        data = runpy.run_path(str(HERE / "command_limit.py"))["test_matrix"](12000)
        (root / "cases.py").write_bytes(data)
        options = ["--stdin", "cases.py"]
        command = READ
    rows = [["--provider", "raft", "-w", BOX, *options, "--", "python3", "-I", "-c", command, str(i)]
            for i in range(ROWS)]
    (root / "batch.json").write_text(json.dumps(rows))
    return len(data), sha256(data).hexdigest()


def measure(binary, kind):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        state = root / "state"
        env = dict(HOME=str(root), STRATO_STATE=str(state), PATH=str(root))
        (root / "python3").symlink_to(sys.executable)
        (root / "raft").write_text(PROVIDER)
        (root / "raft").chmod(0o700)
        size, digest = fixture(root, kind)
        command = [binary, "batch", "batch.json", "--jobs", "1", "--json"]
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            before = time.perf_counter()
            with subprocess.Popen(command, cwd=root, env=env, stdin=subprocess.DEVNULL,
                                  stdout=out, stderr=err) as cli:
                os.waitid(os.P_PID, cli.pid, os.WEXITED | os.WNOWAIT)
                wall = (time.perf_counter() - before) * 1000
                # --jobs 1 runs on the CLI's main thread. Read Linux CPU time
                # after exit but before reaping, excluding the stand-in and child programs.
                cpu = int(Path(f"/proc/{cli.pid}/schedstat").read_text().split()[0]) / 1e6
                _, status, usage = os.wait4(cli.pid, 0)
                cli.returncode = os.waitstatus_to_exitcode(status)
            if cli.returncode or os.fstat(err.fileno()).st_size:
                err.seek(0)
                raise AssertionError((kind, cli.returncode, err.read(512)))
            out.seek(0)
            jobs = json.load(out)
        assert len(jobs) == len({row["id"] for row in jobs}) == ROWS
        assert (root / "dispatches").read_bytes() == b"x" * ROWS
        for i, job in enumerate(jobs):
            assert job["state"] == "done" and job["exit"] == 0
            assert job["stdout_dropped"] == job["stderr_dropped"] == 0
            folder = state / "jobs" / job["id"]
            assert (folder / "stdout").read_bytes() == f"{i} {digest}\n".encode()
            assert not (folder / "stderr").read_bytes()
        total = (usage.ru_utime + usage.ru_stime) * 1000
        assert 0 < cpu < total and wall > 0
        return size, cpu, total, wall


def compare(baseline, candidate):
    result = dict(rows=ROWS, samples=SAMPLES)
    for kind in ("modules", "matrix"):
        results = {"baseline": [], "candidate": []}
        for i in range(SAMPLES):
            pair = [("baseline", baseline), ("candidate", candidate)]
            for key, binary in pair if i % 2 == 0 else reversed(pair):
                results[key].append(measure(binary, kind))
        sizes = {sample[0] for samples in results.values() for sample in samples}
        assert len(sizes) == 1
        result[kind] = {"input_bytes": sizes.pop()}
        for key, samples in results.items():
            _, cpu, total, wall = zip(*samples)
            result[kind][key] = dict(cli_cpu_ms=round(median(cpu), 2), tree_cpu_ms=round(median(total), 2),
                                     wall_ms=round(median(wall), 2))
    # Keep enough margin for runner variance. The matrix requires a second,
    # stronger compression pass and used to repeat both passes for every row.
    matrix = result["matrix"]
    assert matrix["baseline"]["cli_cpu_ms"] > 3 * matrix["candidate"]["cli_cpu_ms"], matrix
    return result


if __name__ == "__main__":
    if not __debug__ or not sys.platform.startswith("linux") or len(sys.argv) != 3:
        raise SystemExit("Run on Linux with assertions enabled: completed_batch.py BASELINE CANDIDATE")
    print(json.dumps(compare(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))))
