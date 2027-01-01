"""Linux offline timing from the account holder's close to a verified result.

Observe the probes, then vary the release point within the next
250 ms backoff. With --ticket, the predecessor is an earlier queued job.
Both binaries get the same ready quota and SSH stand-ins.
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
close_read = 0x10  # IN_CLOSE_NOWRITE. SlotTicket::live opens markers read-only.
cpu = helpers["child_cpu_ms"]


def handoff(binary, offset, *, unlock=False, ticket=False):
    with tempfile.TemporaryDirectory(prefix="slot release ") as tmp:
        root = Path(tmp)
        env = helpers["fixture"](root, "release")
        slot = root / ".slots" / "edge.lock"
        slot.parent.mkdir(mode=0o700)
        if ticket:
            slot = slot.parent / ".wait-edge" / ("a" * 64 + ".wait")
            slot.parent.mkdir(mode=0o700)
        mask = close_read if ticket else close_write
        with slot.open("xb") as holder, os.fdopen(libc.inotify_init1(os.O_CLOEXEC), "rb") as events:
            fcntl.flock(holder, fcntl.LOCK_EX)
            wd = libc.inotify_add_watch(events.fileno(), os.fsencode(slot), mask)
            assert wd >= 0
            start_cpu = cpu()
            cmd = [binary, "run", "--json", "--account", "edge", "--wait-slot", "6", "--", "probe"]
            with subprocess.Popen(cmd, env=env, cwd=root, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
                try:
                    # Watch attempts themselves, independent of process startup time.
                    # Registration can include multiple immediate ticket probes.
                    # Wait for the probe after the 200 ms pause in either mode.
                    previous = None
                    for _ in range(12):
                        assert select.select([events], [], [], 1.5)[0] == [events]
                        assert struct.unpack_from("=iI", events.read1(4096)) == (wd, mask)
                        now = time.monotonic()
                        if previous is not None and now - previous >= .15:
                            break
                        previous = now
                    else:
                        raise AssertionError("account did not enter the long backoff")
                    if unlock:
                        # A second writer can close its handle while the owner
                        # still holds the lock. That must never grant a slot.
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
                        if ticket:
                            slot.unlink()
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


def measure(binary, ticket):
    handoff(binary, 0, unlock=True, ticket=ticket)
    wall, cost = zip(*(handoff(binary, offset, ticket=ticket) for offset in (25, 75, 125, 175, 225)))
    return dict(releases=len(wall), median_handoff_ms=round(median(wall), 3),
                median_total_cpu_ms=round(median(cost), 3))


if __name__ == "__main__":
    ticket = sys.argv[3:] == ["--ticket"]
    if len(sys.argv) != (4 if ticket else 3):
        raise SystemExit("usage: slot_handoff.py BASELINE CANDIDATE [--ticket]")
    old, new = (measure(Path(name).resolve(strict=True), ticket) for name in sys.argv[1:3])
    print(json.dumps({"baseline" if ticket else "v0315": old, "candidate": new}, separators=(",", ":")))
