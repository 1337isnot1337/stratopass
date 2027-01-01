"""Compare terminal input limits on Linux with v0.3.25 and a candidate.

Local Gemini and Raft stand-ins execute the actual shell command. Count bytes
before terminal framing and check the digest of the script seen by Python.
"""
from hashlib import sha256
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

terminal = runpy.run_path(str(Path(__file__).with_name("terminal_cost.py")))


def test_matrix(count):
    rows = (f"    ('linux-x64', 'src/pkg{i % 17}/util{i % 29}.py', 'test_{i % 163}', "
            f"{i % 37}, {i % 101}),\n" for i in range(count))
    return ("cases = [\n" + "".join(rows) + "]\n"
            "from hashlib import sha256\nfrom pathlib import Path\n"
            "print(len(cases), sha256(Path(__file__).read_bytes()).hexdigest())\n").encode()


def sample(binary, provider, workspace, script, expected, stdin=None):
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
        return dict(state="done", dispatches=1, command_bytes=len(wire))


def main():
    baseline, candidate = (Path(arg).resolve() for arg in sys.argv[1:])
    script = test_matrix(12000)
    expected = b"12000 " + sha256(script).hexdigest().encode() + b"\n"
    reader = b"import hashlib,sys\nprint(hashlib.sha256(sys.stdin.buffer.read()).hexdigest())\n"
    digest = sha256(script).hexdigest().encode() + b"\n"
    report = dict(script_bytes=len(script), recovered=0)
    for provider, workspace in (("gemini", terminal["SESSION"]), ("raft", terminal["BOX"])):
        short = [sample(cli, provider, workspace, b"print(7)\n", b"7\n") for cli in (baseline, candidate)]
        assert short[0] == short[1]
        old = sample(baseline, provider, workspace, script, None)
        new = sample(candidate, provider, workspace, script, expected)
        old_stdin = sample(baseline, provider, workspace, reader, None, stdin=script)
        new_stdin = sample(candidate, provider, workspace, reader, digest, stdin=script)
        report[provider] = dict(baseline=old, candidate=new, short_bytes=short[0]["command_bytes"],
                                stdin_baseline=old_stdin, stdin_candidate=new_stdin)
        report["recovered"] += 2
    print(json.dumps(report, separators=(",", ":")))


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 3 or not sys.platform.startswith("linux"):
        raise SystemExit("Run on Linux with assertions enabled: command_limit.py V0325 CANDIDATE")
    main()
