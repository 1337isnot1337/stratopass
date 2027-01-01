"""Compare the two published single-source C++ commands using an offline SSH stand-in.

Run file_command.py BASELINE CANDIDATE on Linux. Use a local C++ compiler.
Agent command sizes include the entire documented shell input with its final
newline. SSH request sizes count the remote command and stdin before transport.
Timings include the local SSH stand-in, staging, compilation and execution.
"""

import json
import os
from pathlib import Path
import runpy
import shlex
import shutil
from statistics import median
import subprocess
import sys
import tempfile
import time

here = Path(__file__).resolve().parent
transport = runpy.run_path(str(here / "input_transfer_cost.py"))
guide = (here.parent / "docs" / "reference.md").read_text(encoding="utf-8")
old = """stratopass run --account NAME --stdin main.cpp --python - -- 'two words' <<'PY'
import subprocess as sp, sys, tempfile
with tempfile.TemporaryDirectory(dir=".") as d:
    rc = sp.call(["c++", "-std=c++17", "-x", "c++", "-", "-o", "app"], cwd=d)
    if rc == 0:
        rc = sp.call(["./app", *sys.argv[1:]], cwd=d, stdin=sp.DEVNULL)
sys.exit(rc if rc >= 0 else 128 - rc)
PY
"""
new = next(line for line in guide.splitlines(keepends=True)
           if line.startswith("stratopass run --account NAME --file main.cpp "))
source = b"""#include <cstdio>
int main(int argc, char **argv) {
    if (argc != 2 || std::getchar() != EOF) return 91;
    std::puts(argv[1]);
    std::fputs("diagnostic", stderr);
    return 23;
}
"""


def sample(cli, example):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "main.cpp").write_bytes(source)
        # Keep the client file out of the working directory of the remote command.
        remote = root / "remote"
        remote.mkdir()
        ssh = root / "ssh"
        ssh.write_text(f"#!{sys.executable} -IS\nimport os\nos.chdir('remote')\n" + transport["SSH"])
        ssh.chmod(0o700)
        (root / "python3").symlink_to(sys.executable)
        for tool in ("timeout", "sh", "c++", "as", "ld"):
            (root / tool).symlink_to(shutil.which(tool))
        env = dict(HOME=tmp, TMPDIR=tmp, PATH=tmp, STRATO_STATE=str(root / "state"), CLI=str(cli))
        first, _, rest = example.partition("\n")
        command = shlex.split(first.removesuffix(" <<'PY'"))
        assert command[:4] == ["stratopass", "run", "--account", "NAME"]
        args = [cli, "run", "--provider", "ssh", "-w", "synthetic", *command[4:]]
        payload = rest.removesuffix("PY\n").encode()
        before = transport["child_cpu_ms"]()
        start = time.perf_counter()
        result = subprocess.run(args, input=payload, cwd=root, env=env, capture_output=True, timeout=30)
        wall = (time.perf_counter() - start) * 1000
        cpu = transport["child_cpu_ms"]() - before
        if (result.returncode, result.stdout, result.stderr) != (23, b"two words\n", b"diagnostic"):
            raise ValueError("incorrect compiler or program outcome")
        job, = (root / "state" / "jobs").iterdir()
        meta = json.loads((job / "meta.json").read_bytes())
        assert meta["state"] == "failed" and meta["exit"] == 23 and meta["id"] == job.name
        assert meta.get("files", 0) == int(example == new)
        wire = remote / "wire"
        assert list(remote.iterdir()) == [wire] and (root / "main.cpp").read_bytes() == source
        cmd, stdin, out, err, rss, peak, receipt = wire.read_text().split()
        assert receipt == "-" and (int(out), int(err)) == (10, 10)
        return dict(shell_bytes=len(example.encode()), request_bytes=int(cmd) + int(stdin),
                    reply_bytes=int(out) + int(err), cli_hwm_kib=int(rss), remote_maxrss_kib=int(peak),
                    elapsed_ms=round(wall, 3), cpu_ms=round(cpu, 3))


if __name__ == "__main__":
    if sys.platform != "linux" or len(sys.argv) != 3:
        sys.exit("Linux usage: file_command.py BASELINE CANDIDATE")
    os.umask(0o077)
    jobs = {"baseline": (Path(sys.argv[1]).resolve(strict=True), old),
            "candidate": (Path(sys.argv[2]).resolve(strict=True), new)}
    results = {k: [] for k in jobs}
    for turn in range(4):
        for name in reversed(jobs) if turn % 2 else jobs:
            row = sample(*jobs[name])
            if turn:
                results[name].append(row)
    report = {"source_bytes": len(source), "samples": 3}
    for name, trials in results.items():
        report[name] = {k: median(d[k] for d in trials) for k in trials[0]}
        for k in ("shell_bytes", "request_bytes", "reply_bytes"):
            assert len({d[k] for d in trials}) == 1
    assert report["candidate"]["shell_bytes"] < report["baseline"]["shell_bytes"]
    print(json.dumps(report))
