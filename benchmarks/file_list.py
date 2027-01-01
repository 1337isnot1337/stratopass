"""Compare repeated --file paths with Git's NUL output on Linux, offline."""
import json
import os
from pathlib import Path
import resource
from statistics import median
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]


def tracked(*paths):
    return subprocess.check_output(["git", "ls-files", "-z", "--", *paths], cwd=ROOT, timeout=10)


def plans(before, after, root, env, explicit, paths, command):
    listing = root / "inputs"
    listing.write_bytes(paths)
    checks = {}
    expected = None
    rows = 256
    for name, binary, options in (("baseline", before, explicit), ("repeated", after, explicit),
                                  ("listed", after, ["--files0-from", str(listing)])):
        manifest = root / "plan.json"
        batch = [["--provider", "local", *options, "--", *command, str(i)] for i in range(rows)]
        manifest.write_text(json.dumps(batch, separators=(",", ":")), encoding="utf-8")
        args = [binary, "batch", manifest]

        def call(*flags):
            p = subprocess.run([*args, *flags], cwd=ROOT, env=env, capture_output=True, timeout=20, check=True)
            assert not p.stderr
            return p.stdout

        preview = call("--dry-run", "--json")
        if expected is None:
            expected = preview
            assert len(json.loads(expected)) == rows
        assert preview == expected
        checks[name] = dict(input_bytes=manifest.stat().st_size + (len(paths) if name == "listed" else 0))
        samples = []
        for _ in range(4):
            start = resource.getrusage(resource.RUSAGE_CHILDREN)
            assert call("--check") == b"planned\t256\n"
            end = resource.getrusage(resource.RUSAGE_CHILDREN)
            samples.append((end.ru_utime + end.ru_stime - start.ru_utime - start.ru_stime) * 1000)
        checks[name]["median_cpu_ms"] = round(median(samples[1:]), 3)
    assert checks["repeated"]["input_bytes"] == checks["baseline"]["input_bytes"]
    assert checks["listed"]["input_bytes"] * 4 < checks["baseline"]["input_bytes"]
    return dict(rows=rows, **checks)


def check(before, after):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        state = root / "state"
        # No provider clients. Only the local file wrapper can start.
        (root / "python3").symlink_to(sys.executable)
        env = dict(HOME=tmp, PATH=tmp, TMPDIR=tmp, STRATO_STATE=str(state))

        def run(binary, options, selection, *command, dry=False):
            args = [binary, "run", "--provider", "local", "--json"]
            if dry:
                args.append("--dry-run")
            result = subprocess.run([*args, *options, "--", *command], input=selection, cwd=ROOT, env=env,
                                    capture_output=True, timeout=40, check=True)
            assert not result.stderr
            return json.loads(result.stdout)

        paths = tracked("CMakeLists.txt", "completions", "include", "src")
        assert paths.endswith(b"\0")
        names = [os.fsdecode(p) for p in paths[:-1].split(b"\0")]
        explicit = [arg for name in names for arg in ("--file", name)]
        piped = ["--files0-from", "-"]
        command = ["cmake", "-S", ".", "-B", "build"]
        old = run(before, explicit, b"", *command, dry=True)
        new = run(after, piped, paths, *command, dry=True)
        assert old == new and new["files"] == len(names) >= 40
        batch = plans(before, after, root, env, explicit, paths, command)
        assert not list(state.rglob("meta.json"))

        # Run the actual package checks from just their six inputs.
        files = tracked("CMakeLists.txt", "scripts/install.sh", "scripts/install.ps1",
                        "scripts/publish.py", "src/main.cpp", "tests/publish.py")
        result = run(after, piped, files, "python3", "-I", "tests/publish.py")
        assert result["files"] == 6 and result["state"] == "done" and result["exit"] == 0
        assert len(list(state.rglob("meta.json"))) == 1
        # Include each argument's terminating NUL. Count the pipe separately.
        def size(args):
            return sum(len(os.fsencode(arg)) + 1 for arg in args)
        assert size(piped) + len(paths) < size(explicit)
        return dict(batch=batch, preview_files=len(names), explicit_argv_bytes=size(explicit), piped_argv_bytes=size(piped),
                    list_bytes=len(paths), release_test_files=result["files"], release_test_exit=result["exit"])


if __name__ == "__main__":
    if len(sys.argv) != 3 or not __debug__:
        sys.exit("Run file_list.py BASELINE CANDIDATE with assertions enabled")
    print(json.dumps(check(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))))
