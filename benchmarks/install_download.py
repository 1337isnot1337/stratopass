"""Count bytes fetched by a Linux or macOS installer using a local release.

Run install_download.py INSTALLER DIST. The curl stand-in copies only two
known files. It records payload bytes, excluding HTTP and the script itself.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile


CURL = r"""#!/bin/bash
set -euo pipefail
[[ $1 == -q && $2 == -fsSL && $3 == --proto && $4 == '=https' && $5 == --proto-redir && $6 == '=https' ]]
shift 6
[[ $1 == --connect-timeout && $3 == --max-time && $5 == --retry ]]
shift 6
[[ $# == 3 && $1 == -o && $3 == https://github.com/1337isnot1337/stratopass/releases/download/v* ]]
name=${3##*/}
[[ $name == SHA256SUMS || $name == "$ARCHIVE" ]]
[[ $2 == "$HOME/.local/bin/.stratopass."*/"$name" ]]
printf '%s\n' "$name" >>"$TRACE"
cp "$FIXTURES/$name" "$2"
"""


def compare(installer, dist):
    system = {"Linux": "linux", "Darwin": "macos"}[os.uname().sysname]
    arch = {"x86_64": "x86_64", "aarch64": "arm64", "arm64": "arm64"}[os.uname().machine]
    archive = f"stratopass-{system}-{arch}.tar.gz"
    with tarfile.open(dist / archive) as package:
        binary = package.extractfile("bin/stratopass").read()
    full = (dist / "SHA256SUMS").read_bytes()
    minimal = b"".join(line for line in full.splitlines(keepends=True) if not line.startswith(b"#"))
    binary_hash = hashlib.sha256(binary).hexdigest()
    assert f"{hashlib.sha256((dist / archive).read_bytes()).hexdigest()}  {archive}\n".encode() in minimal
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        tools = root / "tools"
        tools.mkdir()
        for tool in "bash uname mkdir stat mktemp rm sha256sum shasum tar gzip chmod ln mv cmp cp sysctl".split():
            path = shutil.which(tool, path=os.defpath)
            if path:
                (tools / tool).symlink_to(path)
        curl = tools / "curl"
        curl.write_text(CURL)
        curl.chmod(0o700)
        (root / archive).symlink_to(dist / archive)
        trace = root / "requests"
        env = dict(HOME=str(root), TMPDIR=str(root), PATH=str(tools), TRACE=str(trace),
                   ARCHIVE=archive, FIXTURES=str(root))
        dest = root / ".local/bin/stratopass"

        def install(manifest):
            trace.write_bytes(b"")
            (root / "SHA256SUMS").write_bytes(manifest)
            result = subprocess.run(["bash", installer], cwd=root, env=env, stdin=subprocess.DEVNULL,
                                    capture_output=True, timeout=30)
            assert result.returncode == 0 and not result.stderr, result.stderr[:128]
            assert dest.read_bytes() == binary and os.access(dest, os.X_OK)
            requests = trace.read_text().splitlines()
            return requests, sum((root / file).stat().st_size for file in requests)

        first, initial = install(full)
        inode = dest.stat().st_ino
        fallback, previous = install(minimal)
        repeat, current = install(full)
        assert first == fallback == ["SHA256SUMS", archive] and dest.stat().st_ino == inode
        assert repeat == ["SHA256SUMS"] and current == len(full) < previous
        assert f"# {binary_hash}  {archive}/bin/stratopass\n".encode() in full
        return dict(first_bytes=initial, archive_only_repeat_bytes=previous, repeat_bytes=current,
                    archive_bytes=(dist / archive).stat().st_size, repeat_requests=len(repeat))


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 3:
        raise SystemExit("Run install_download.py INSTALLER DIST with assertions enabled")
    print(json.dumps(compare(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))))
