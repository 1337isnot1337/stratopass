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

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    state = root / "state"
    env = dict(HOME=tmp, PATH=os.defpath, STRATO_STATE=str(state), TEST_TOKEN=env_secret)

    def cli(*args):
        # A restrictive caller umask could hide world-readable file creation.
        result = subprocess.run([binary, *args], cwd=root, env=env, umask=0,
                                stdin=subprocess.DEVNULL, capture_output=True,
                                text=True, timeout=10)
        assert result.returncode >= 0, result
        if args[0] in ("list", "status"):
            for secret in (arg_secret, env_secret):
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
