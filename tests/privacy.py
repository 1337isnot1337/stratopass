"""Offline privacy and path checks for local job history."""

import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile


binary = Path(sys.argv[1]).resolve()
arg_secret = "private-argument-7319"
env_secret = "private-environment-8542"
name_secret = "private-filename-3621"
source_secret = "private-source-9064"
canaries = (arg_secret, env_secret, name_secret, source_secret)

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    state = root / "state"
    env = dict(HOME=tmp, PATH=os.defpath, STRATO_STATE=str(state), TEST_TOKEN=env_secret)

    def cli(*args, data=None):
        # A restrictive caller umask could hide world-readable file creation.
        result = subprocess.run([binary, *args], cwd=root, env=env, umask=0,
                                input=data, stdin=subprocess.DEVNULL if data is None else None,
                                capture_output=True, text=True, timeout=10)
        assert result.returncode >= 0, result
        if "--json" in args:
            for secret in canaries:
                assert secret not in result.stdout and secret not in result.stderr, args
        return result

    def rejected(job_id):
        result = cli("status", job_id, "--json")
        assert result.returncode != 0, result

    result = cli("run", "--provider", "local", "--", sys.executable, "-c",
                 "import os, sys; print(sys.argv[1]); print(os.environ['TEST_TOKEN'], file=sys.stderr)",
                 arg_secret)
    assert result.returncode == 0, result
    [meta] = (state / "jobs").glob("*/meta.json")
    job = meta.parent
    assert re.fullmatch("[0-9a-f]{16}", job.name), job
    for path in (state, state / "jobs", job):
        mode = path.lstat().st_mode
        assert stat.S_ISDIR(mode) and stat.S_IMODE(mode) == 0o700, (path, oct(mode))
    for path in (meta, job / "stdout", job / "stderr"):
        mode = path.lstat().st_mode
        assert stat.S_ISREG(mode) and stat.S_IMODE(mode) == 0o600, (path, oct(mode))
    assert (job / "stdout").read_text() == arg_secret + "\n"
    assert (job / "stderr").read_text() == env_secret + "\n"

    for invalid in ("", "a" * 15, "a" * 17, "g" * 16, "A" * 16,
                    "./" + job.name, "../jobs/" + job.name, str(job)):
        rejected(invalid)

    listing = cli("list", "--json")
    status = cli("status", job.name, "--json")
    assert listing.returncode == status.returncode == 0, (listing, status)
    [entry] = json.loads(listing.stdout)
    assert entry["id"] == json.loads(status.stdout)["id"] == job.name

    # Keep the original ID and valid record so only the symlink changes.
    for path in (meta, job, state / "jobs"):
        target = path.rename(root / path.name)
        path.symlink_to(target)
        rejected(job.name)
        listing = cli("list", "--json")
        if listing.returncode == 0:
            assert json.loads(listing.stdout) == [], listing
        path.unlink()
        target.rename(path)

    # The private log proves the source and argument reached Python even though
    # neither belongs in the plan, the reported result or persisted metadata.
    (root / "python3").symlink_to(sys.executable)
    env["PATH"] = tmp
    source = root / (name_secret + ".py")
    body = f"import sys\nprint('{source_secret}', sys.argv[1])\n"
    source.write_text(body)
    for filename, data in ((source.name, None), ("-", body)):
        options = ["--provider", "local", "--json", "--python", filename, "--", arg_secret]
        before = set((state / "jobs").iterdir())
        plan = cli("run", "--dry-run", *options, data=data)
        assert plan.returncode == 0 and json.loads(plan.stdout)["state"] == "planned", plan
        assert set((state / "jobs").iterdir()) == before

        result = cli("run", *options, data=data)
        assert result.returncode == 0, result
        record = json.loads(result.stdout)
        assert record["python_script"] is True and record["state"] == "done", record
        folder = state / "jobs" / record["id"]
        assert (folder / "stdout").read_text() == f"{source_secret} {arg_secret}\n"
        saved = (folder / "meta.json").read_text()
        assert all(secret not in saved for secret in canaries)
        assert cli("status", record["id"], "--json").returncode == 0
        assert not (folder / "script").exists() and not (folder / "request").exists()
        assert source.read_text() == body
    assert cli("list", "--json").returncode == 0
