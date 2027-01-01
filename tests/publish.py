"""Offline checks for assembling a release from per-platform CI artifacts."""
import hashlib
import io
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tarfile
import tempfile
from unittest import TestCase
from unittest.mock import patch
import zipfile


repo = Path(__file__).resolve().parents[1]
publisher = repo / "scripts" / "publish.py"
release = runpy.run_path(str(publisher))
targets = ("linux-x86_64", "linux-arm64", "macos-x86_64", "macos-arm64",
           "windows-x86_64", "windows-arm64")


def installer_tag(root):
    path = root / "scripts/install.sh"
    versions = re.findall(r"^version=(.*)$", path.read_text(encoding="utf-8"), re.MULTILINE)
    if len(versions) != 1 or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", versions[0]):
        raise ValueError(f"{path}: expected one version=X.Y.Z declaration")
    return "v" + versions[0]


def check_version_sources(root):
    declarations = {
        "CMakeLists.txt": "project(stratopass VERSION 1.2.3 LANGUAGES CXX)\n",
        "scripts/install.sh": "version=1.2.3\n",
        "scripts/install.ps1": "$version = '1.2.3'\n",
        "src/main.cpp": 'if (action == "--version") { std::cout << "stratopass 1.2.3\\n"; }\n',
    }
    for name, text in declarations.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    check_versions = release["check_versions"]
    checks = TestCase()
    with patch.dict(check_versions.__globals__, ROOT=root):
        assert installer_tag(root) == "v1.2.3"
        check_versions("v1.2.3")
        check_versions(None)
        for name, text in declarations.items():
            path = root / name
            for invalid in ("", text * 2, text.replace("1.2.3", "1.2.4")):
                path.write_text(invalid, encoding="utf-8")
                with checks.assertRaisesRegex(ValueError, re.escape(name)):
                    check_versions("v1.2.3")
                # Branch builds derive their expected version from CMake.
                with checks.assertRaisesRegex(ValueError, "expected one .*version"):
                    check_versions(None)
            path.write_text(text, encoding="utf-8")

    for invalid in ("", "version=1.2\n", declarations["scripts/install.sh"] * 2):
        (root / "scripts/install.sh").write_text(invalid, encoding="utf-8")
        with checks.assertRaisesRegex(ValueError, r"install\.sh: expected one version"):
            installer_tag(root)


def artifact(root, target, payload=None):
    folder = root / target
    folder.mkdir(parents=True, exist_ok=True)
    if payload is None:
        payload = target.encode("ascii")  # Deliberately not an executable.
    if target.startswith("windows-"):
        archive = folder / f"stratopass-{target}.zip"
        with zipfile.ZipFile(archive, "w") as package:
            package.writestr("bin/stratopass.exe", payload)
    else:
        archive = folder / f"stratopass-{target}.tar.gz"
        with tarfile.open(archive, "w:gz") as package:
            member = tarfile.TarInfo("bin/stratopass")
            member.mode = 0o755
            member.size = len(payload)
            package.addfile(member, io.BytesIO(payload))
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    (folder / "SHA256SUMS").write_bytes(f"{digest}  {archive.name}\n".encode())
    return archive


with tempfile.TemporaryDirectory(prefix="release checks ") as temp:
    root = Path(temp)
    tag = installer_tag(repo)
    check_version_sources(root / "version sources")
    artifacts = root / "CI artifacts"

    def reject(case, reason, version=tag):
        dist = root / case
        result = subprocess.run([sys.executable, "-I", publisher, artifacts, dist, version],
                                cwd=repo, capture_output=True, timeout=10)
        assert result.returncode == 1 and reason in result.stderr, (case, result)
        assert not dist.exists() or not list(dist.iterdir()), case

    # Exercise CLI validation before any unrelated target's binary is inspected.
    assert set(release["MACHINES"]) == set(targets)
    first = next(iter(release["MACHINES"]))
    archives = [artifact(artifacts, target) for target in targets if target != first]
    reject("incomplete", b"expected regular files")
    archive = artifact(artifacts, first)
    archives.append(archive)
    reject("wrong version", b"version matching v9.9.9", "v9.9.9")
    reject("missing tag prefix", b"expected a release tag", tag[1:])

    sums = archive.parent / "SHA256SUMS"
    valid = sums.read_bytes()
    sums.write_bytes(b"not-a-hash  " + archive.name.encode() + b"\n")
    reject("malformed digest", b"expected a single checksum")
    sums.write_bytes(valid + valid)
    reject("duplicate digest", b"expected a single checksum")
    sums.write_bytes(b"0" * 64 + valid[64:])
    reject("incorrect digest", b"SHA-256 mismatch")
    sums.write_bytes(valid.replace(archive.name.encode(), b"other.tar.gz"))
    reject("wrong checksum name", b"expected a single checksum")
    renamed = archive.rename(archive.with_name("other.tar.gz"))
    sums.write_bytes(valid.replace(archive.name.encode(), renamed.name.encode()))
    reject("wrong archive name", b"expected regular files")
    renamed.rename(archive)
    sums.write_bytes(valid)
    reject("invalid executable", b"expected exactly one StratoPass executable")

    # Exercise the Unix header checks and hash the complete member, including
    # the body after the header. Windows uses an independent receipt.
    executables = {}
    for target, machine in release["MACHINES"].items():
        if target.startswith("windows-"):
            continue
        header = bytearray(64)
        if target.startswith("linux-"):
            header[:7] = b"\x7fELF\x02\x01\x01"
            header[16:18] = (3).to_bytes(2, "little")
            header[18:20] = machine.to_bytes(2, "little")
        else:
            header[:4] = b"\xcf\xfa\xed\xfe"
            header[4:8] = machine.to_bytes(4, "little")
            header[12:16] = (2).to_bytes(4, "little")
        payload = bytes(header) + target.encode("ascii")
        path = artifact(artifacts, target, payload)
        executables[path.name] = hashlib.sha256(payload).hexdigest()

    dist = root / "release"
    assemble = release["assemble"]
    with patch.dict(assemble.__globals__, windows_binary=lambda *_: True):
        assemble(artifacts, dist, tag)
    assert {p.name for p in dist.iterdir()} == {"SHA256SUMS", *(p.name for p in archives)}
    expected = []
    for path in archives:
        data = path.read_bytes()
        assert (dist / path.name).read_bytes() == data, path.name
        expected.append(f"{hashlib.sha256(data).hexdigest()}  {path.name}")
        if path.name in executables:
            expected.append(f"# {executables[path.name]}  {path.name}/bin/stratopass")
    assert sorted((dist / "SHA256SUMS").read_bytes().decode("ascii").splitlines()) == sorted(expected)
