"""Validate CI artifacts and stage their release files without publishing."""
import argparse
import filecmp
import gzip
import hashlib
from pathlib import Path
import re
import stat
import tarfile
import tempfile
import zipfile
import zlib


ROOT = Path(__file__).resolve().parents[1]
# ELF e_machine, Mach-O cputype, and PE Machine, respectively.
MACHINES = {
    "linux-arm64": 183,
    "linux-x86_64": 62,
    "macos-arm64": 0x0100000C,
    "macos-x86_64": 0x01000007,
    "windows-arm64": 0xAA64,
    "windows-x86_64": 0x8664,
}


def check_versions(tag):
    patterns = {
        "CMakeLists.txt": r"^project\(\s*stratopass\s+VERSION\s+([0-9.]+)(?=\s|\))",
        "scripts/install.sh": r"^version=([0-9.]+)$",
        "scripts/install.ps1": r"^\$version\s*=\s*'([0-9.]+)'$",
        "src/main.cpp": (r'if\s*\(\s*action\s*==\s*"--version"\s*\)\s*\{\s*'
                         r'std::cout\s*<<\s*"stratopass ([0-9.]+)\\n"\s*;'),
    }
    found = {path: re.findall(pattern, (ROOT / path).read_text(encoding="utf-8"), re.MULTILINE)
             for path, pattern in patterns.items()}
    if tag is None:  # A branch push has no release tag. Still check all four declarations.
        project = found["CMakeLists.txt"]
        if len(project) != 1:
            raise ValueError("CMakeLists.txt: expected one project version")
        tag = "v" + project[0]
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
        raise ValueError("expected a release tag vX.Y.Z")
    for path, versions in found.items():
        if versions != [tag[1:]]:
            raise ValueError(f"{path}: expected one version matching {tag}, found {versions}")


def windows_binary(path, machine):
    with zipfile.ZipFile(path) as package:
        entries = [e for e in package.infolist() if e.filename.replace("\\", "/") == "bin/stratopass.exe"]
        if len(entries) != 1 or stat.S_ISLNK(entries[0].external_attr >> 16):
            return False
        if package.testzip() is not None:
            raise ValueError(f"{path.name}: ZIP integrity check failed")
        with package.open(entries[0]) as exe:
            dos = exe.read(64)
            if len(dos) != 64 or dos[:2] != b"MZ":
                return False
            offset = int.from_bytes(dos[60:64], "little")
            if offset < 64 or offset + 26 > entries[0].file_size:
                return False
            exe.seek(offset)
            pe = exe.read(26)
            return (pe[:4] == b"PE\0\0" and int.from_bytes(pe[4:6], "little") == machine
                    and pe[24:26] == b"\x0b\x02")  # PE32+


def unix_digest(path, machine, linux):
    header = None
    digest = hashlib.sha256()
    with gzip.open(path, "rb") as stream:
        with tarfile.open(fileobj=stream, mode="r:") as package:
            for entry in package:
                if entry.name != "bin/stratopass":
                    continue  # Includes macOS AppleDouble metadata.
                if header is not None or not entry.isfile():
                    return None
                with package.extractfile(entry) as exe:
                    header = exe.read(64)
                    digest.update(header)
                    for block in iter(lambda: exe.read(1024 * 1024), b""):
                        digest.update(block)
        # Tar stops at the first zero block. Read to gzip EOF to verify the CRC and length.
        while stream.read(1024 * 1024):
            pass
    if header is None:
        return None
    if linux:
        valid = (len(header) == 64 and header[:7] == b"\x7fELF\x02\x01\x01"
                 and int.from_bytes(header[16:18], "little") in (2, 3)  # executable or PIE
                 and int.from_bytes(header[18:20], "little") == machine)
    else:
        valid = (len(header) >= 32 and header[:4] == b"\xcf\xfa\xed\xfe"
                 and int.from_bytes(header[4:8], "little") == machine
                 and int.from_bytes(header[12:16], "little") == 2)  # MH_EXECUTE
    return digest.hexdigest() if valid else None


def stage_archive(artifacts, stage, target, machine):
    windows = target.startswith("windows-")
    name = f"stratopass-{target}" + (".zip" if windows else ".tar.gz")
    folder = artifacts / target
    source, sums = folder / name, folder / "SHA256SUMS"
    if folder.is_symlink() or any(p.is_symlink() or not p.is_file() for p in (source, sums)):
        raise ValueError(f"{folder}: expected regular files {name} and SHA256SUMS")
    record = re.fullmatch(r"([0-9a-fA-F]{64}) [ *]" + re.escape(name) + r"\n?",
                          sums.read_text(encoding="ascii"))
    if not record:
        raise ValueError(f"{sums}: expected a single checksum for {name}")

    # Hash the same bytes we stage. Never unpack members onto disk or execute them.
    dest = stage / name
    digest = hashlib.sha256()
    with source.open("rb") as src, dest.open("xb") as dst:
        for block in iter(lambda: src.read(1024 * 1024), b""):
            digest.update(block)
            dst.write(block)
    if digest.hexdigest() != record[1].lower():
        raise ValueError(f"{name}: SHA-256 mismatch")
    executable = ""
    if windows:
        valid = windows_binary(dest, machine)
    else:
        member = unix_digest(dest, machine, target.startswith("linux-"))
        valid = member is not None
        # A comment keeps the six archive records usable by sha256sum -c.
        executable = f"# {member}  {name}/bin/stratopass\n"
    if not valid:
        raise ValueError(f"{name}: expected exactly one StratoPass executable for {target}")
    return f"{digest.hexdigest()}  {name}\n" + executable


def assemble(artifacts, dist, tag):
    check_versions(tag)
    dist.mkdir(parents=True, exist_ok=True)
    if dist.is_symlink():
        raise ValueError(f"{dist}: refusing a symlink as the release directory")
    existing = list(dist.iterdir())
    with tempfile.TemporaryDirectory(dir=dist) as tmp:
        stage = Path(tmp)
        records = [stage_archive(artifacts, stage, target, machine)
                   for target, machine in MACHINES.items()]
        files = list(stage.iterdir())
        manifest = stage / "SHA256SUMS"
        manifest.write_bytes("".join(records).encode("ascii"))
        files.append(manifest)
        if existing:
            # A retry may reuse identical output. Never replace unrelated or stale files.
            if {p.name for p in existing} != {p.name for p in files} or any(
                    p.is_symlink() or not p.is_file() or not filecmp.cmp(p, stage / p.name, shallow=False)
                    for p in existing):
                raise ValueError(f"{dist}: release directory must be empty or identical")
            return
        for path in files:
            path.rename(dist / path.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifacts_dir", type=Path)
    parser.add_argument("dist_dir", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("tag", nargs="?", help="release tag vX.Y.Z")
    mode.add_argument("--dry-run", action="store_true", help="stage a branch build using the CMake version")
    args = parser.parse_args()
    try:
        assemble(args.artifacts_dir, args.dist_dir, args.tag)
    except (OSError, ValueError, EOFError, tarfile.TarError, zipfile.BadZipFile, zlib.error) as error:
        parser.exit(1, f"Release validation failed: {error}\n")
