"""Compare dispatch order on two Linux builds using a private offline account.

Pause the first waiter after it has seen a busy slot twice. Free the slot
and try both an immediate request and another waiter before resuming it.
No user process, configured provider or network connection is involved.
"""
from contextlib import ExitStack
import fcntl
import json
import os
from pathlib import Path
import runpy
import select
import signal
import subprocess
import sys
import tempfile

helpers = runpy.run_path(str(Path(__file__).with_name("wait_slot.py")))
libc = helpers["LIBC"]


def sample(binary, crash=False):
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        root = Path(tmp)
        env = helpers["fixture"](root, "order")
        registry = root / "accounts.json"
        registry.write_text(json.dumps({"accounts": json.loads(registry.read_bytes())["accounts"]}))
        (root / "ssh").write_text("""#!/bin/sh
case "$*" in
  *first*) printf A ;;
  *second*) printf B ;;
  *arriving*) printf N ;;
  *) exit 70 ;;
esac >> "$HOME/calls"
""")
        options = dict(cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE)
        slot = root / ".slots" / "edge.lock"
        slot.parent.mkdir(mode=0o700)
        lock = stack.enter_context(slot.open("xb"))
        fcntl.flock(lock, fcntl.LOCK_EX)
        watch = libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
        if watch < 0:
            raise OSError("inotify unavailable")
        stack.callback(os.close, watch)
        if libc.inotify_add_watch(watch, os.fsencode(slot), helpers["IN_CLOSE_WRITE"]) < 0:
            raise OSError("cannot watch test slot")

        def reap(proc):
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=3)

        def start(name, wait):
            proc = subprocess.Popen([binary, "run", "--account", "edge", "--json",
                                     "--wait-slot", str(wait), "--", name], **options)
            stack.callback(reap, proc)
            return proc

        def finish(proc):
            out, err = proc.communicate(timeout=5)
            record = json.loads(out)
            if err or (record["state"], proc.returncode) not in (("done", 0), ("blocked", 125)):
                raise ValueError("unexpected outcome")
            return record["state"]

        first = start("first", 10)
        for _ in range(2):
            if not select.select([watch], [], [], 3)[0] or not os.read(watch, 4096):
                raise TimeoutError("missing first waiter")
        first.send_signal(signal.SIGSTOP)
        if not os.WIFSTOPPED(os.waitpid(first.pid, os.WUNTRACED)[1]):
            raise ValueError("waiter was not suspended")
        fcntl.flock(lock, fcntl.LOCK_UN)
        listing = subprocess.run([binary, "accounts", "--json"], timeout=3, check=True, **options)
        busy = json.loads(listing.stdout)["edge"]["busy"]
        immediate = finish(start("arriving", 0))
        second = start("second", 10)
        # A correct implementation keeps this one queued until the older
        # process resumes or exits. The earlier build dispatches immediately.
        if immediate == "done":
            if not select.select([second.stdout], [], [], 3)[0]:
                raise TimeoutError("baseline did not start the second job")
        elif select.select([second.stdout], [], [], .35)[0]:
            raise AssertionError("second job finished while the first was suspended")
        if crash:
            first.kill()
            if first.wait(timeout=3) != -signal.SIGKILL:
                raise ValueError("failed to end synthetic waiter")
        else:
            first.send_signal(signal.SIGCONT)
            if finish(first) != "done":
                raise ValueError("first job never ran")
        if finish(second) != "done":
            raise ValueError("second job never ran")
        if list((slot.parent / ".wait-edge").glob("*.wait")):
            raise AssertionError("orphaned account ticket")
        return dict(busy=busy, immediate=immediate, order=(root / "calls").read_text())


def main():
    if len(sys.argv) != 3:
        raise SystemExit("usage: slot_order.py BASELINE CANDIDATE")
    old, new = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
    previous = sample(old)
    ready = sample(new)
    lost = sample(new, crash=True)
    assert previous == dict(busy=False, immediate="done", order="NBA"), previous
    assert ready == dict(busy=True, immediate="blocked", order="AB"), ready
    assert lost == dict(busy=True, immediate="blocked", order="B"), lost
    print(json.dumps(dict(v0312=previous, candidate=ready, interrupted=lost), separators=(",", ":")))


if __name__ == "__main__":
    main()
