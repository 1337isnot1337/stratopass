"""Compare terminal input limits on Linux with v0.3.25 and a candidate.

Local Gemini and Raft stand-ins execute the actual shell command. Count bytes
before terminal framing and check the digest of the script seen by Python.
With v0.3.27 first, add --preview to check plans and waits for an occupied slot.
With v0.3.28 first, use --dock to check the smaller Dock portal limit.
With v0.3.29 first, use --batch to measure CPU before dispatching repeated inputs.
"""
import fcntl
from hashlib import sha256, shake_256
import json
from pathlib import Path
import resource
import runpy
from statistics import median
import subprocess
import sys
import tempfile
import time

terminal = runpy.run_path(str(Path(__file__).with_name("terminal_cost.py")))


def test_matrix(count):
    rows = (f"    ('linux-x64', 'src/pkg{i % 17}/util{i % 29}.py', 'test_{i % 163}', "
            f"{i % 37}, {i % 101}),\n" for i in range(count))
    return ("cases = [\n" + "".join(rows) + "]\n"
            "from hashlib import sha256\nfrom pathlib import Path\n"
            "print(len(cases), sha256(Path(__file__).read_bytes()).hexdigest())\n").encode()


def sample(binary, provider, workspace, script, expected, stdin=None, *, preview=False):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        state = root / "state"
        env = dict(HOME=str(root), PATH=str(root), STRATO_STATE=str(state))
        (root / "python3").symlink_to(sys.executable)
        tools = terminal["TOOLS"].replace('cd "$HOME"', 'cd "$HOME"\nprintf x >>calls')
        tools = tools.replace("dispatch() {", "dispatch() {\n    printf x >>dispatches")
        for name in ("agy", "tmux", "raft"):
            tool = root / name
            tool.write_text(tools)
            tool.chmod(0o700)
        cmd = [binary, "run", "--json", "--provider", provider, "-w", workspace, "--python", "-"]
        if stdin is not None:
            (root / "records").write_bytes(stdin)
            cmd += ["--stdin", "records"]
        if preview:
            p = subprocess.run([*cmd[:2], "--dry-run", *cmd[2:]], cwd=root, env=env, input=script,
                               capture_output=True, check=True, timeout=10)
            predicted = json.loads(p.stdout)["command_bytes"]
            assert not state.exists() and not (root / "calls").exists()
        result = subprocess.run(cmd, cwd=root, env=env, input=script, capture_output=True, timeout=20)
        report = json.loads(result.stdout)
        job, = (state / "jobs").iterdir()
        assert report["id"] == job.name and report["provider"] == provider
        if expected is None:
            assert result.returncode == 125 and report["state"] == "blocked" and report["exit"] is None
            assert not (root / "calls").exists() and not (root / "wire").exists()
            return dict(state="blocked", dispatches=0)
        assert result.returncode == 0 and report["state"] == "done" and report["exit"] == 0
        assert (root / "calls").is_file() and (root / "dispatches").read_bytes() == b"x"
        assert (job / "stdout").read_bytes() == expected and not (job / "stderr").read_bytes()
        assert report["stdout_dropped"] == report["stderr_dropped"] == 0
        wire = (root / "wire").read_bytes()
        assert 0 < len(wire) < 128 * 1024 and all(32 <= c <= 126 for c in wire)
        if preview:
            assert len(wire) == predicted
        return dict(state="done", dispatches=1, command_bytes=len(wire))


def busy(binary, provider, workspace):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        registry = root / "accounts.json"
        profile = dict(provider=provider, workspace=workspace)
        registry.write_text(json.dumps({"accounts": {"vm": profile}}))
        registry.chmod(0o600)
        state = root / "state"
        env = dict(HOME=str(root), STRATO_ACCOUNTS=str(registry), STRATO_STATE=str(state), PATH=str(root))
        (root / "blob").write_bytes(shake_256(b"large binary").digest(128 * 1024))
        args = ["--account", "vm", "--wait-slot", "1", "--stdin", "blob", "--", "wc", "-c"]
        (root / "batch").write_text(json.dumps([args]))
        (root / ".slots").mkdir(mode=0o700)

        def call(*options):
            return subprocess.run([binary, *options], env=env, cwd=root, timeout=8, capture_output=True)

        with (root / ".slots/vm.lock").open("wb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            plan = call("run", "--dry-run", "--json", *args)
            check = call("batch", "batch", "--check")
            assert not state.exists()
            start = time.monotonic()
            p = call("run", "--json", *args)
            elapsed = round((time.monotonic() - start) * 1000, 2)
        job = json.loads(p.stdout)
        assert p.returncode == 125 and job["state"] == "blocked"
        assert plan.returncode == check.returncode
        if plan.returncode:
            assert plan.returncode == 125 and not plan.stdout and not check.stdout
            limit = {"dock": 112, "raft": 120}.get(provider, 128)
            size = f"{limit} KiB".encode()
            assert size in plan.stderr and size in check.stderr
            assert job["command_bytes"] >= limit * 1024 and job["slot_wait_ms"] == 0
        else:
            assert job["message"] == "account slot busy" and job["slot_wait_ms"] > 0
        return dict(preview_exit=plan.returncode, check_exit=check.returncode, elapsed_ms=elapsed,
                    slot_wait_ms=job.get("slot_wait_ms"), command_bytes=job.get("command_bytes"))


def batch_cpu(binary, option, data, count):
    # A held account lock stops each worker after the final command encoding.
    # Include all preflight, parsing, job metadata and slot checks in both runs.
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        registry = root / "accounts.json"
        account = dict(provider="gemini", workspace=terminal["SESSION"])
        registry.write_text(json.dumps({"accounts": {"vm": account}}))
        registry.chmod(0o600)
        state = root / "state"
        env = dict(HOME=str(root), PATH=str(root), STRATO_STATE=str(state), STRATO_ACCOUNTS=str(registry))
        (root / "cases.py").write_bytes(data)
        rows = [["--account", "vm", "--tail", "44000" if i % 2 else "512", "--timeout", str(60 + i),
                 option, "cases.py", "--", "probe", str(i)] for i in range(count)]
        (root / "batch").write_text(json.dumps(rows))
        (root / ".slots").mkdir(mode=0o700)

        def cpu():
            result = resource.getrusage(resource.RUSAGE_CHILDREN)
            return result.ru_utime + result.ru_stime

        with (root / ".slots/vm.lock").open("wb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            start = cpu()
            run = subprocess.run([binary, "batch", "batch", "--json", "--jobs", "1"],
                                 cwd=root, env=env, capture_output=True, timeout=45)
            elapsed = (cpu() - start) * 1000
        assert run.returncode == 125 and not run.stderr
        jobs = json.loads(run.stdout)
        assert len({job["id"] for job in jobs}) == len(jobs) == count
        for i, job in enumerate(jobs):
            assert job["timeout"] == 60 + i and job["tail"] == (44000 if i % 2 else 512)
            assert job["state"] == "blocked" and job["message"] == "account slot busy"
            assert "started_ms" not in job
        return round(elapsed, 2)


def compare_batch(baseline, candidate):
    data = test_matrix(12000)
    count, samples = 16, 3
    report = dict(input_bytes=len(data), rows=count, samples=samples)
    for option in ("--python", "--stdin", "--file"):
        results = {baseline: [], candidate: []}
        for i in range(samples):
            order = (baseline, candidate) if i % 2 == 0 else (candidate, baseline)
            for binary in order:
                results[binary].append(batch_cpu(binary, option, data, count))
        old, new = median(results[baseline]), median(results[candidate])
        assert old > 3 * new > 0
        report[option[2:]] = dict(baseline_cpu_ms=old, candidate_cpu_ms=new)
    return report


def main():
    baseline, candidate = (Path(arg).resolve() for arg in sys.argv[1:3])
    if sys.argv[3:] == ["--batch"]:
        print(json.dumps(compare_batch(baseline, candidate)))
        return
    if sys.argv[3:] == ["--dock"]:
        old, new = (busy(cli, "dock", "build.01") for cli in (baseline, candidate))
        assert old["preview_exit"] == 0 and new["preview_exit"] == 125
        print(json.dumps(dict(dock=dict(baseline=old, candidate=new))))
        return
    script = test_matrix(12000)
    expected = b"12000 " + sha256(script).hexdigest().encode() + b"\n"
    reader = b"import hashlib,sys\nprint(hashlib.sha256(sys.stdin.buffer.read()).hexdigest())\n"
    digest = sha256(script).hexdigest().encode() + b"\n"
    preview = sys.argv[3:] == ["--preview"]
    report = dict(script_bytes=len(script))
    if not preview:
        report["recovered"] = 0
    for provider, workspace in (("gemini", terminal["SESSION"]), ("raft", terminal["BOX"])):
        if preview:
            old, new = (busy(cli, provider, workspace) for cli in (baseline, candidate))
            assert old["preview_exit"] == 0 and new["preview_exit"] == 125
            fit = sample(candidate, provider, workspace, script, expected, preview=True)
            report[provider] = dict(baseline=old, candidate=new, fitted_bytes=fit["command_bytes"])
            continue
        short = [sample(cli, provider, workspace, b"print(7)\n", b"7\n") for cli in (baseline, candidate)]
        # Raft later gained a handler that stops the program on cancellation,
        # and Gemini saves its receipt on the VM for recovery.
        assert 0 <= short[1]["command_bytes"] - short[0]["command_bytes"] <= (
            256 if provider == "raft" else terminal["GROWTH"])
        old = sample(baseline, provider, workspace, script, None)
        new = sample(candidate, provider, workspace, script, expected)
        old_stdin = sample(baseline, provider, workspace, reader, None, stdin=script)
        new_stdin = sample(candidate, provider, workspace, reader, digest, stdin=script)
        report[provider] = dict(baseline=old, candidate=new, short_bytes=short[0]["command_bytes"],
                                stdin_baseline=old_stdin, stdin_candidate=new_stdin)
        report["recovered"] += 2
    print(json.dumps(report, separators=(",", ":")))


if __name__ == "__main__":
    if (not __debug__ or not sys.platform.startswith("linux") or len(sys.argv) < 3 or
            sys.argv[3:] not in ([], ["--preview"], ["--dock"], ["--batch"])):
        raise SystemExit("Run on Linux with assertions enabled: command_limit.py BASELINE CANDIDATE [--preview | --dock | --batch]")
    main()
