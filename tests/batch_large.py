"""Offline batch boundary, preflight and exit 125 checks on Linux and Windows."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


cli = Path(sys.argv[1]).resolve(strict=True)
python = [sys.executable, "-I", "-S", "-c"]
local = ["--provider", "local", "--", *python]

with tempfile.TemporaryDirectory(prefix="stratopass batch ") as tmp:
    root = Path(tmp)
    state = root / "job state"
    config = root / "config.json"
    manifest = root / "batch rows.json"
    marker = root / "unexpected execution"
    env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT")
           if key in os.environ}
    env.update(HOME=tmp, USERPROFILE=tmp, APPDATA=tmp, LOCALAPPDATA=tmp, TEMP=tmp, TMP=tmp,
               TMPDIR=tmp, STRATO_STATE=str(state), STRATO_CONFIG=str(config))

    def invoke(*args):
        return subprocess.run([cli, *args], cwd=root, env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=60)

    def batch(rows, *options):
        manifest.write_text(json.dumps(rows), encoding="utf-8")
        return invoke("batch", manifest, "--json", *options)

    # Distinct timeouts expose repeated, dropped or reordered plans at the limit.
    touch = ["from pathlib import Path; import sys; Path(sys.argv[1]).touch()", str(marker)]
    rows = [["--timeout", str(i), *local, *touch] for i in range(1, 257)]
    result = batch(rows, "--dry-run")
    assert result.returncode == 0, result
    plans = json.loads(result.stdout)
    assert [p["timeout"] for p in plans] == list(range(1, 257)), plans
    assert all(p["provider"] == "local" and p["state"] == "planned" and
               p["exit"] is None and "id" not in p for p in plans), plans
    assert not marker.exists() and not any(state.rglob("meta.json"))

    # This is valid manifest syntax. Only run option validation rejects row 256.
    rows[-1] = ["--timeout", "0", *local, *touch]
    result = batch(rows, "--jobs", "2")
    assert result.returncode != 0 and b"batch entry 256" in result.stderr, result
    assert not marker.exists() and not any(state.rglob("meta.json")), result

    # An absolute, nonexistent provider executable blocks before any connection.
    offline = {"provider": "codex", "workspace": "offline.invalid",
               "bin": str(root / "missing-ssh.exe")}
    profiles = {"offline": offline, "peer": offline}
    config.write_text(json.dumps({"profiles": profiles}), encoding="utf-8")
    config.chmod(0o600)
    blocked = ["--profile", "offline", "--", *python, *touch]
    failed = [*local, "print('ran', end=''); raise SystemExit(125)"]
    ok = [*local, "pass"]
    later = [*local, "raise SystemExit(7)"]

    # Both batches return 125. Only the middle job that ran has an exit and output.
    for row, expected, output in ((failed, ("failed", 125), b"ran"),
                                  (blocked, ("blocked", None), b"")):
        result = batch([ok, row, later], "--jobs", "2")
        assert result.returncode == 125, result
        jobs = json.loads(result.stdout)
        assert [(j["state"], j["exit"]) for j in jobs] == [("done", 0), expected, ("failed", 7)], jobs
        assert len({j["id"] for j in jobs}) == 3, jobs
        logs = invoke("logs", jobs[1]["id"])
        assert logs.returncode == 0 and logs.stdout == output, logs
        assert not marker.exists()

    # Only the profile whose cwd changed after preflight should be refused before job creation.
    profiles["offline"] = dict(offline, cwd="different checkout")
    rewrite = [*local, "import sys; from pathlib import Path; "
               "Path(sys.argv[1]).write_text(sys.argv[2], encoding='utf-8')",
               str(config), json.dumps({"profiles": profiles})]
    peer = ["--profile", "peer", "--", *python, *touch]
    result = batch([rewrite, blocked, peer], "--jobs", "1")
    assert result.returncode == 125, result
    writer, changed, unchanged = json.loads(result.stdout)
    assert writer["exit"] == 0 and not marker.exists(), result
    assert changed["state"] == "blocked" and "id" not in changed, changed
    # The unchanged target reaches the existing missing-executable guard.
    assert unchanged["state"] == "blocked" and "id" in unchanged, unchanged

    # Both workers finish before the failed report. Recover in manifest order.
    manifest.write_text(json.dumps([later, ok]), encoding="utf-8")
    if os.name != "nt":
        # A read-only descriptor fails without raising SIGPIPE.
        with open(os.devnull, "rb") as sink:
            preview = subprocess.run([cli, "batch", manifest, "--check"], cwd=root, env=env,
                                     stdin=subprocess.DEVNULL, stdout=sink, stderr=subprocess.PIPE, timeout=10)
        assert preview.returncode == 125 and b"cannot write batch preview" in preview.stderr, preview
    for flags in ([], ["--json"]):
        reader, writer = os.pipe()
        os.close(reader)
        with os.fdopen(writer, "wb") as sink:
            p = subprocess.run([cli, "batch", manifest, "--jobs", "2", *flags], cwd=root, env=env,
                               stdin=subprocess.DEVNULL, stdout=sink, stderr=subprocess.PIPE, timeout=30)
        assert p.returncode == 125 and b"Do not resubmit" in p.stderr, p
        lookup = p.stderr.decode().partition("stratopass status ")[2].split()
        assert len(lookup) == 3 and lookup[-1] == "--brief", p
        saved = invoke("status", *lookup)
        assert saved.returncode == 0 and saved.stdout == b"failed\t7\ndone\t0\n", saved
        assert invoke("wait", *lookup).returncode == 7
