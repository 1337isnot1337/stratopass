"""Offline CLI coverage. Only the fake execution host has an rclone executable."""
import fcntl
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile


cli = Path(sys.argv[1]).resolve()
fake = r'''
import os, shutil, sys
from pathlib import Path

assert sys.argv[1] == "copyto" and sys.argv[-3] == "--"
assert not sys.stdin.buffer.read()
src, dst = sys.argv[-2:]
download = ":" in src
remote = src if download else dst
assert remote in ("google:StratoPass/cache-v1/linux-v1.tar.gz",
                  "onedrive:StratoPass/cache-v1/linux-v1.tar.gz")
blob = Path.home() / remote.split(":")[0]
with (Path.home() / "calls").open("a") as log:
    print("get" if download else "put", file=log)
print("secret provider diagnostics", file=sys.stderr)
if os.environ.get("FAIL") == "hang":
    __import__("time").sleep(30)
if os.environ.get("FAIL") == ("get" if download else "put"):
    sys.exit(7)
if download and not blob.exists():
    sys.exit(3)
shutil.copyfile(blob if download else src, dst if download else blob)
'''


def executable(path, text):
    path.write_text(text)
    path.chmod(0o700)


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    host = root / "host"
    host.mkdir()
    (host / "timeout").symlink_to(shutil.which("timeout"))
    (host / "python3").symlink_to(sys.executable)
    executable(host / "rclone", "#!/usr/bin/env python3\n" + fake)
    executable(root / "ssh", """#!/bin/sh
set -eu
while [ "$1" != -- ]; do shift; done
[ "$2" = vm ]
export PATH="$HOME/host:/usr/bin:/bin"
exec /bin/sh -c "$3"
""")
    env = dict(HOME=tmp, STRATO_STATE=str(root / "state"), PATH=tmp)
    calls = root / "calls"
    spec = "google:linux-v1:target"

    def invoke(*args, fail="", stdin=b""):
        return subprocess.run([cli, *args], cwd=root, env=dict(env, FAIL=fail), input=stdin,
                              capture_output=True, timeout=10)

    for value in ["drive", "drive:key", ":key:x", "-x:key:x", "x:y:/tmp", "x:y:..", "x:k:.",
                  "x:key:a/b", "x:K:target", "x::target", "x:y:target:other", "x:../y:t",
                  "x:token=foo:t", "x:y:.git", "x:y:t;echo", "x:" + "a" * 129 + ":t"]:
        assert invoke("run", "-w", "vm", "--cache", value, "--", "true").returncode
    for extra in [["--provider", "claude"], ["-w", "vm", "--file", "ssh"],
                  ["-w", "vm", "--script", "ssh"], ["-w", "vm", "--python", "ssh"],
                  ["-w", "vm", "--cache", spec]]:
        assert invoke("run", "--dry-run", *extra, "--cache", spec, "--", "true").returncode
    assert invoke("run", "-w", "vm", "--cache", spec).returncode
    preview = invoke("run", "-w", "vm", "--dry-run", "--json", "--cache", spec, "--", "true")
    plan = json.loads(preview.stdout)
    assert plan["state"] == "planned" and plan["cache"] and plan["argc"] == 1
    assert b"linux-v1" not in preview.stdout
    assert not calls.exists() and not (root / "state").exists()

    def build(work, program, *, status=0, fail="", remote="google", capture=False):
        work.mkdir(exist_ok=True)
        calls.write_text("")
        opts = ["--provider", "ssh", "--capture", "4096"] if capture else []
        result = invoke("run", "-w", "vm", *opts, "--cwd", work, "--stdin", "-",
                        "--cache", f"{remote}:linux-v1:target", "--", "python3", "-c",
                        "from pathlib import Path; import os, sys; "
                        "assert sys.stdin.buffer.read() == b'input'; "
                        "assert sys.argv[1:] == [\"a'b $HOME\", '']; " + program,
                        "a'b $HOME", "", fail=fail, stdin=b"input")
        assert result.returncode == status and b"secret" not in result.stderr, result
        assert not list(work.glob(".stratopass-cache-*"))
        return result

    create = ("p=Path('target/bin'); p.parent.mkdir(); p.write_bytes(b'build' * 32768); "
              "p.chmod(0o755); os.link(p, 'target/other'); os.symlink('../secret', 'target/link')")
    for remote in ("google", "onedrive"):
        work = root / ("cold-" + remote)
        result = build(work, create, remote=remote)
        assert b"miss" in result.stderr and calls.read_text() == "get\nput\n", result
        archive = root / remote
        initial = archive.read_bytes()
        new = root / ("new-" + remote)
        result = build(new, "print(Path('target/bin').read_bytes() == Path('target/other').read_bytes()); "
                            "assert os.access('target/bin', os.X_OK); "
                            "Path('target/bin').write_bytes(b'failed'); sys.exit(23)",
                       remote=remote, capture=True, status=23)
        assert result.stdout == b"True\n" and b"restored" in result.stderr, result
        assert not (new / "target/link").is_symlink()
        assert calls.read_text() == "get\n" and archive.read_bytes() == initial
        result = build(work, "print('warm')", remote=remote, fail="put")
        assert result.stdout == b"warm\n" and b"save failed" in result.stderr
        assert calls.read_text() == "put\n" and archive.read_bytes() == initial

    # A killed transfer leaves scratch data that the next run removes.
    work = root / "killed"
    (work / "target").mkdir(parents=True)
    (work / "target/f").write_text("x")
    result = invoke("run", "-w", "vm", "--cwd", work, "--timeout", "3", "--cache", spec, "--", "true", fail="hang")
    assert result.returncode == 124 and list(work.glob(".stratopass-cache-*")), result
    live = work / ".stratopass-cache-live"
    live.mkdir()
    fd = os.open(live, os.O_RDONLY)
    fcntl.flock(fd, fcntl.LOCK_EX)
    assert invoke("run", "-w", "vm", "--cwd", work, "--cache", spec, "--", "true").returncode == 0
    assert list(work.glob(".stratopass-cache-*")) == [live]
    os.close(fd)
    build(work, "pass")

    # Bad downloads never overwrite the last good remote, or partially restore.
    work = root / "bad"
    result = build(work, "print('ok')", fail="get")
    assert calls.read_text() == "get\n" and result.stdout == b"ok\n"
    blob = root / "google"
    for kind in ("crc", "traversal", "absolute", "symlink", "hardlink", "fifo"):
        if kind == "crc":
            blob.write_bytes(initial[:-8] + bytes(8))
        else:
            with tarfile.open(blob, "w:gz") as tar:
                good = tarfile.TarInfo("good")
                good.size = 1
                tar.addfile(good, io.BytesIO(b"x"))
                outside = root / "escape"
                bad = tarfile.TarInfo({"absolute": str(outside), "traversal": "../../../escape"}.get(kind, "bad"))
                bad.type = {"symlink": tarfile.SYMTYPE, "hardlink": tarfile.LNKTYPE,
                            "fifo": tarfile.FIFOTYPE}.get(kind, tarfile.REGTYPE)
                bad.linkname = "good"
                tar.addfile(bad)
        result = build(work, "assert not Path('target').exists()")
        assert b"restore failed" in result.stderr and calls.read_text() == "get\n", (kind, result)
        assert not (root / "escape").exists()

    (work / "target").symlink_to(root)
    result = build(work, "print('skip')")
    assert b"restore failed" in result.stderr and not calls.read_text()
    assert all(b"linux-v1" not in path.read_bytes() for path in (root / "state/jobs").glob("*/meta.json"))

    # A build started by the MCP server must not inherit uv's private environment.
    stub = root / "stub/mcp/server"
    stub.mkdir(parents=True)
    (stub / "fastmcp.py").write_text(
        "class FastMCP:\n    def __init__(self, name): pass\n"
        "    def tool(self):\n        return lambda f: setattr(self, 'f', f) or f\n"
        "    def run(self, transport): print(self.f())\n")
    executable(root / "fakecli", '#!/bin/sh\n[ -z "$VIRTUAL_ENV" ] && [ "$PATH" = /nonexistent ] || exit 1\n'
                                 'echo \'{"id":"1","state":"done","exit":0}\'\n')
    server = Path(__file__).resolve().parents[1] / "scripts/cache_mcp.py"
    result = subprocess.run([sys.executable, "-S", server, "--cli", root / "fakecli", "--local", "--cwd", ".",
                             "--cache", spec, "--", "true"], capture_output=True, timeout=10,
                            env=dict(PYTHONPATH=str(root / "stub"), VIRTUAL_ENV=sys.base_prefix,
                                     UV_RUN_RECURSION_DEPTH="1", PATH=sys.base_prefix + "/bin:/nonexistent"))
    assert b"'done'" in result.stdout, result
