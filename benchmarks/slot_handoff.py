"""Linux offline timing from the account holder's close to a verified result.

Observe five failed probes, then vary the release point within the next
250 ms backoff. Both binaries get the same ready quota and SSH stand-ins.
"""
import fcntl
import json
import os
from pathlib import Path
import runpy
import select
from statistics import median
import struct
import subprocess
import sys
import tempfile
import time

helpers = runpy.run_path(str(Path(__file__).with_name("wait_slot.py")))
libc = helpers["LIBC"]
close_write = helpers["IN_CLOSE_WRITE"]
cpu = helpers["child_cpu_ms"]


def handoff(binary, offset, *, unlock=False):
    with tempfile.TemporaryDirectory(prefix="slot release ") as tmp:
        root = Path(tmp)
        env = helpers["fixture"](root, "release")
        slot = root / ".slots" / "edge.lock"
        slot.parent.mkdir(mode=0o700)
        with slot.open("xb") as holder, os.fdopen(libc.inotify_init1(os.O_CLOEXEC), "rb") as events:
            fcntl.flock(holder, fcntl.LOCK_EX)
            wd = libc.inotify_add_watch(events.fileno(), os.fsencode(slot), close_write)
            assert wd >= 0
            start_cpu = cpu()
            cmd = [binary, "run", "--json", "--account", "edge", "--wait-slot", "6", "--", "probe"]
            with subprocess.Popen(cmd, env=env, cwd=root, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
                try:
                    # Watch attempts themselves, independent of process startup time.
                    for _ in range(5):
                        assert select.select([events], [], [], 1.5)[0] == [events]
                        assert struct.unpack_from("=iI", events.read1(4096)) == (wd, close_write)
                    if unlock:
                        # An inventory reader can close a writable handle while
                        # the actual holder keeps its lock. Never dispatch on that.
                        for _ in range(10):
                            slot.open("r+b").close()
                            time.sleep(0.01)
                    else:
                        time.sleep(offset / 1000)
                    assert not (root / "calls").stat().st_size and child.poll() is None
                    start = time.perf_counter()
                    if unlock:
                        fcntl.flock(holder, fcntl.LOCK_UN)  # No further close event.
                    else:
                        holder.close()
                    out, err = child.communicate(timeout=3)
                    delay = (time.perf_counter() - start) * 1000
                finally:
                    if child.poll() is None:
                        child.kill()
            cost = cpu() - start_cpu
            assert child.returncode == 0 and not err and json.loads(out)["state"] == "done"
            assert (root / "calls").read_bytes() == b"QS"
            return delay, cost


def measure(binary):
    handoff(binary, 0, unlock=True)
    wall, cost = zip(*(handoff(binary, offset) for offset in (25, 75, 125, 175, 225)))
    return dict(releases=len(wall), median_handoff_ms=round(median(wall), 3),
                median_total_cpu_ms=round(median(cost), 3))


if __name__ == "__main__":
    old, new = (measure(Path(name).resolve(strict=True)) for name in sys.argv[1:])
    print(json.dumps(dict(v0315=old, candidate=new), separators=(",", ":")))
