"""Linux offline slot regression check, one observation per case.

One four-second budget covers all waits. CPU includes CLI startup and all
reaped children (including cancel). The one-second expiry runs no adapter
or transport, so its CPU measures the whole blocked command. These single
samples are diagnostic counts, not estimates of typical release latency.
"""
import ctypes
import json
import os
from pathlib import Path
import selectors
import struct
import subprocess
import sys
import tempfile
import time

if sys.platform != "linux":
    raise SystemExit("wait_slot.py requires Linux inotify and flock")
import fcntl
import resource


CASES = ("default", "free", "busy", "expire", "release", "lost_reply", "cancel")
LIBC = ctypes.CDLL(None)
LIBC.inotify_init1.argtypes = [ctypes.c_int]
LIBC.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
IN_CLOSE_WRITE = 0x08


def fixture(root, case):
    # Same ready account and private PATH as the offline account lock tests.
    quota, ssh = root / "quota", root / "ssh"
    quota.write_text("""#!/bin/sh
printf Q >> "$HOME/calls"
[ "$#:$1" = 1:accounts ] || exit 1
echo '{"edge":{"state":"ready","busy":false,"age_s":1,"remaining_pct":{"weekly":50}}}'
""")
    code = 255 if case == "lost_reply" else 0
    ssh.write_text('#!/bin/sh\nprintf S >> "$HOME/calls"\nexit %d\n' % code)
    for tool in (ssh, quota):
        tool.chmod(0o700)
    (root / "calls").touch()
    registry = root / "accounts.json"
    edge = dict(provider="ssh", workspace="my-host", bin=str(ssh))
    registry.write_text(json.dumps(dict(accounts=dict(edge=edge), quota_command=str(quota))))
    registry.chmod(0o600)
    return dict(HOME=str(root), PATH=str(root), STRATO_ACCOUNTS=str(registry),
                STRATO_STATE=str(root / "state"), STRATO_CONFIG=str(root / "config.json"))


def child_cpu_ms():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return (usage.ru_utime + usage.ru_stime) * 1000


def remaining(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError
    return left


def sample(binary, case, root, deadline):
    env = fixture(root, case)
    slot = root / ".slots" / "edge.lock"
    slot.parent.mkdir(mode=0o700)
    calls = root / "calls"
    args = [binary, "run", "--json", "--account", "edge"]
    wait = 0 if case in ("default", "busy") else 1
    if wait:
        args.extend(["--wait-slot", str(wait)])
    args.extend(["--", "probe"])
    options = dict(cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                   stderr=subprocess.PIPE)
    gated = case in ("release", "lost_reply", "cancel")
    with slot.open("xb") as lock, os.fdopen(LIBC.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK), "rb", 0) as watch:
        if case not in ("default", "free"):
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if gated:
            wd = LIBC.inotify_add_watch(watch.fileno(), os.fsencode(slot), IN_CLOSE_WRITE)
            if wd < 0:
                raise ValueError("cannot watch account slot")
        cpu = child_cpu_ms()
        start = time.monotonic()
        with subprocess.Popen(args, **options) as cli:
            try:
                if gated:
                    # An open precedes flock. Closing the O_RDWR descriptor while
                    # we still hold the lock proves a failed attempt completed.
                    with selectors.DefaultSelector() as events:
                        events.register(watch, selectors.EVENT_READ)
                        events.register(cli.stdout, selectors.EVENT_READ)
                        ready = events.select(remaining(deadline))
                    if (len(ready) != 1 or ready[0][0].fileobj is not watch or
                            struct.unpack_from("=iI", watch.read(4096)) != (wd, IN_CLOSE_WRITE) or
                            calls.stat().st_size or cli.poll() is not None):
                        raise ValueError("no clean contended attempt")
                    if case == "cancel":
                        job, = (root / "state" / "jobs").iterdir()
                        ack = subprocess.run([binary, "cancel", job.name, "--json"], **options,
                                             check=True, timeout=remaining(deadline))
                        if ack.stderr or json.loads(ack.stdout).get("cancel_requested") is not True:
                            raise ValueError("cancellation not acknowledged")
                    else:
                        fcntl.flock(lock, fcntl.LOCK_UN)
                out, err = cli.communicate(timeout=remaining(deadline))
            finally:
                if cli.returncode is None:
                    cli.kill()
        wall = (time.monotonic() - start) * 1000
        cpu = child_cpu_ms() - cpu

    result = json.loads(out)
    job, = (root / "state" / "jobs").iterdir()
    expected = ("done", 0, 0)
    if case in ("busy", "expire"):
        expected = ("blocked", None, 125)
        if result.get("message") != "account slot busy":
            raise ValueError("wrong block reason")
        if case == "busy" and wall >= 900:
            raise ValueError("default slot did not fail promptly")
        if case == "expire" and (not 950 <= wall < 2000 or cpu >= 500):
            raise ValueError("unexpected expiry or excessive CPU while blocked")
    elif case == "cancel":
        expected = ("cancelled", 130, 130)
    elif case == "lost_reply":
        expected = ("unknown", None, 125)
    started = case not in ("busy", "expire", "cancel")
    trace = calls.read_bytes()
    if (err or (result["state"], result["exit"], cli.returncode) != expected or
            result["id"] != job.name or result["account"] != "edge" or
            result.get("wait_slot", 0) != wait or ("started_ms" in result) != started or
            trace != (b"QS" if started else b"")):
        raise ValueError("unexpected slot outcome or call order")
    return dict(case=case, quota_calls=trace.count(b"Q"), dispatches=trace.count(b"S"),
                wall_ms=round(wall, 3), total_child_cpu_ms=round(cpu, 3))


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: wait_slot.py CANDIDATE")
    deadline = time.monotonic() + 4
    binary = Path(sys.argv[1]).resolve(strict=True)
    for case in CASES:
        try:
            with tempfile.TemporaryDirectory() as tmp:
                row = sample(binary, case, Path(tmp).resolve(), deadline)
            remaining(deadline)
        except Exception:
            # Never echo paths, commands or child output.
            raise SystemExit(f"wait-slot regression failed in {case}") from None
        print(json.dumps(row))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except Exception:
        raise SystemExit("wait-slot benchmark setup failed") from None
