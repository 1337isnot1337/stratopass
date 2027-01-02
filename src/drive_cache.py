"""Embedded in StratoPass. Run on the execution host, under the job deadline."""
from contextlib import contextmanager
import fcntl
import gzip
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile


MAX_FILES = 200_000
MAX_BYTES = 4 * 1024**3
SCRATCH = ".stratopass-cache-"


def note(message):
    print("stratopass cache: " + message, file=sys.stderr, flush=True)


def copy(source, destination):
    # Keep diagnostics (which can include URLs) and build stdin out of rclone.
    return subprocess.run(
        ["rclone", "copyto", "--ask-password=false", "--checksum", "--max-depth", "1",
         "--max-transfer", "4G", "--retries", "1", "--", source, destination],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ).returncode


def pack(directory, archive):
    count = size = 0

    def fail(error):
        raise error

    # Cargo can hard-link a binary into multiple directories. Store each name
    # independently, without following symlinks or opening devices and pipes.
    with gzip.GzipFile(archive, "wb", compresslevel=1, mtime=0) as stream:
        with tarfile.open(fileobj=stream, mode="w|") as tar:
            for root, dirs, files, fd in os.fwalk(directory, onerror=fail):
                dirs.sort()
                for name in sorted(dirs + files):
                    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                        continue
                    count += 1
                    size += info.st_size if stat.S_ISREG(info.st_mode) else 0
                    if count > MAX_FILES or size > MAX_BYTES:
                        raise ValueError("cache too large")
                    entry = tarfile.TarInfo(str((Path(root) / name).relative_to(directory)))
                    entry.mode = 0o700 if stat.S_ISDIR(info.st_mode) else 0o600 | (info.st_mode & 0o111)
                    entry.mtime = 0 if stat.S_ISDIR(info.st_mode) else info.st_mtime
                    if stat.S_ISDIR(info.st_mode):
                        entry.type = tarfile.DIRTYPE
                        tar.addfile(entry)
                    else:
                        entry.size = info.st_size
                        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                        with os.fdopen(os.open(name, flags, dir_fd=fd), "rb") as src:
                            if not os.path.samestat(info, os.fstat(src.fileno())):
                                raise ValueError("file changed")
                            tar.addfile(entry, src)
    if not count or archive.stat().st_size > MAX_BYTES:
        raise ValueError("empty or oversized cache")


def unpack(archive, stage):
    size = 0
    count = 0
    with gzip.open(archive, "rb") as stream:
        with tarfile.open(fileobj=stream, mode="r|") as tar:
            for entry in tar:
                count += 1
                size += entry.size
                if count > MAX_FILES or size > MAX_BYTES or entry.size < 0:
                    raise ValueError("cache too large")
                if any(part in ("", ".", "..") for part in entry.name.split("/")):
                    raise ValueError("invalid path")
                path = stage / entry.name
                if entry.isdir():
                    path.mkdir(parents=True, exist_ok=True)
                elif entry.type in (tarfile.REGTYPE, tarfile.AREGTYPE) and not entry.issparse():
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with tar.extractfile(entry) as src, path.open("xb") as dst:
                        shutil.copyfileobj(src, dst, 1024 * 1024)
                    path.chmod(0o600 | (entry.mode & 0o111))
                    os.utime(path, (entry.mtime, entry.mtime))
                else:
                    raise ValueError("invalid entry")
            # A tar ends in two zero blocks and up to a record of padding. Consume
            # through the tar reader so its buffered bytes and the gzip CRC count.
            tail = tar.fileobj.read(tarfile.RECORDSIZE + 1)
            if not count or len(tail) < tarfile.BLOCKSIZE or len(tail) > tarfile.RECORDSIZE or any(tail):
                raise ValueError("invalid archive")


def lock(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise
    return fd


@contextmanager
def scratch_dir():
    with tempfile.TemporaryDirectory(dir=".", prefix=SCRATCH) as scratch:
        fd = lock(scratch)
        try:
            yield Path(scratch)
        finally:
            os.close(fd)


def sweep():
    # A deadline or cancellation kills the helper before it can clean up.
    for path in Path(".").glob(SCRATCH + "*"):
        try:
            fd = lock(path)
        except OSError:
            continue
        shutil.rmtree(path, ignore_errors=True)
        os.close(fd)


def restore(directory, remote):
    if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
        raise ValueError("unsafe directory")
    if directory.exists() and any(directory.iterdir()):
        note("using existing directory")
        return
    with scratch_dir() as scratch:
        archive = scratch / "cache.tar.gz"
        status = copy(remote, archive)
        if status in (3, 4):  # rclone directory/file not found
            note("miss")
            return
        if status or not archive.is_file():
            raise OSError("download failed")
        stage = scratch / "stage"
        stage.mkdir(mode=0o700)
        unpack(archive, stage)
        stage.rename(directory)  # Atomic, fails if another build populated it.
        note("restored")


def save(directory, remote):
    if directory.is_symlink() or not directory.is_dir() or not any(directory.iterdir()):
        note("no cache to save")
        return
    with scratch_dir() as scratch:
        archive = scratch / "cache.tar.gz"
        pack(directory, archive)
        if copy(archive, remote):
            raise OSError("upload failed")
        note("saved")


def main():
    name, key, folder = sys.argv[1].split(":")
    directory = Path(folder)
    remote = f"{name}:StratoPass/cache-v1/{key}.tar.gz"
    sweep()
    try:
        restore(directory, remote)
    except Exception:
        # Never replace an unreadable snapshot with the result of a cold build.
        note("restore failed, skipping save")
        remote = None

    try:
        status = subprocess.run(sys.argv[2:]).returncode
    except OSError as error:
        print(error.strerror, file=sys.stderr)
        return 127 if isinstance(error, FileNotFoundError) else 126
    if not status and remote:
        try:
            save(directory, remote)
        except Exception:
            note("save failed")
    return status if status >= 0 else 128 - status


sys.exit(main())
