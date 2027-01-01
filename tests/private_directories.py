"""Exercise fresh state on Linux filesystems with inheritable group access."""
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile

if sys.platform != "linux" or not shutil.which("setfacl"):
    sys.exit(0)

cli = Path(sys.argv[1]).resolve()
with tempfile.TemporaryDirectory() as tmp:
    home = Path(tmp)
    acl = subprocess.run(["setfacl", "-dm", "u::rwx,g::rwx,o::---", home],
                         env=dict(os.environ, LC_ALL="C"), capture_output=True, timeout=5)
    if b"Operation not supported" in acl.stderr:
        sys.exit(0)
    acl.check_returncode()
    store = home / "new" / "state"
    registry = home / "user" / "config" / "accounts.json"
    env = dict(HOME=tmp, PATH=os.defpath, STRATO_STATE=str(store), STRATO_ACCOUNTS=str(registry))

    def run(*args, code=0):
        p = subprocess.run([cli, *args], env=env, cwd=tmp, stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=15)
        assert p.returncode == code, p
        return p.stdout

    def private(directory):
        assert directory.is_dir()
        assert directory.stat().st_mode & 0o777 == 0o700, directory

    # Existing writable directories must stay untouched and be rejected.
    unsafe = home / "shared"
    unsafe.mkdir()
    mode = stat.S_IMODE(unsafe.stat().st_mode)
    assert mode & 0o020
    env["STRATO_STATE"] = str(unsafe)
    run("health", "--brief", code=125)
    assert stat.S_IMODE(unsafe.stat().st_mode) == mode and not list(unsafe.iterdir())
    env["STRATO_STATE"] = str(store)

    assert run("run", "--provider", "local", "--", "/bin/echo", "ok") == b"ok\n"
    (job,) = (store / "jobs").iterdir()
    for directory in (store.parent, store, store / "jobs", job):
        private(directory)
    assert run("result", job.name) == b"ok\n"

    run("accounts", "add", "build", "--provider", "codex", "-w", "profile", "--bin", "/bin/true")
    assert b"build" in run("accounts", "--brief")
    for directory in (registry.parent.parent, registry.parent, registry.parent / ".slots"):
        private(directory)
    assert registry.stat().st_mode & 0o777 == 0o600
