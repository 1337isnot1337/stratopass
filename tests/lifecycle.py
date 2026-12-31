"""Offline checks for concurrent detached jobs, output replay and cancellation."""

from contextlib import ExitStack
import ctypes
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time


cli = Path(sys.argv[1]).resolve()
worker = r"""
import fcntl, os, sys
from pathlib import Path

marker = Path(sys.argv[1])
with marker.open("wb") as ready, (marker.parent / "gate").open("rb") as gate:
    fcntl.flock(ready, fcntl.LOCK_EX)
    os.write(1, b"out\0" + marker.name.encode())
    os.write(2, b"err\0" + marker.name.encode())
    ready.write(b"1")
    ready.flush()
    fcntl.flock(gate, fcntl.LOCK_SH)
sys.exit(int(sys.argv[2]))
"""


def reap_workers():
    # Keep the state directory alive until detached runners finish their writes.
    grace = time.monotonic() + 5
    stuck = set()
    while True:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            break
        if pid:
            continue
        if time.monotonic() >= grace:
            # Only our unreaped children can appear here. Killing a stuck runner
            # can orphan its own worker, which we adopt on the next iteration.
            for child in Path("/proc/thread-self/children").read_text().split():
                stuck.add(child)
                os.kill(int(child), signal.SIGKILL)
            if time.monotonic() >= grace + 3:
                raise TimeoutError(f"Could not reap children: {stuck}")
        time.sleep(.02)
    assert not stuck, f"Detached workers failed to exit: {stuck}"


# Linux re-parents detached descendants to this test, including on partial submit.
PR_SET_CHILD_SUBREAPER = 36
if ctypes.CDLL(None, use_errno=True).prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) != 0:
    raise OSError(ctypes.get_errno(), "prctl(PR_SET_CHILD_SUBREAPER)")

with tempfile.TemporaryDirectory() as tmp, ExitStack() as cleanup:
    cleanup.callback(reap_workers)
    root = Path(tmp)
    env = dict(os.environ, HOME=tmp, STRATO_STATE=str(root / "state"))
    # Share one budget across all commands, leaving cleanup time under CTest's 60s.
    deadline = time.monotonic() + 45

    def remaining():
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise TimeoutError("Lifecycle test exceeded 45s")
        return seconds

    def invoke(*args, code=0):
        result = subprocess.run([cli, *args], cwd=root, env=env,
                                capture_output=True, timeout=remaining())
        assert result.returncode == code, result
        return result.stdout, result.stderr

    def check_jobs(expected):
        rows = json.loads(invoke("list", "--json")[0])
        assert len(rows) == len(expected), rows
        assert {row["id"] for row in rows} == set(expected), rows
        for row in rows:
            job = row["id"]
            status = json.loads(invoke("status", job, "--json")[0])
            for record in (row, status):
                assert record["id"] == job, record
                assert (record["state"], record["exit"]) == expected[job], record

    # Capture both pipes so an inherited descriptor also prevents a successful detach.
    submissions = {}
    ids = {}
    # Closing this descriptor releases every worker even on an assertion or crash.
    with (root / "gate").open("wb") as gate:
        fcntl.flock(gate, fcntl.LOCK_EX)
        for name, code in (("success", 0), ("failure", 7), ("cancel", 0)):
            process = cleanup.enter_context(subprocess.Popen(
                [cli, "submit", "--provider", "local", "--", sys.executable,
                 "-c", worker, root / name, str(code)], cwd=root, env=env,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE))
            cleanup.callback(process.kill)
            submissions[name] = process
        for name, process in submissions.items():
            out, err = process.communicate(timeout=remaining())
            assert process.returncode == 0, (name, out, err)
            job = out.decode().strip()
            assert job and job not in ids.values(), (out, ids)
            ids[name] = job

        # No worker can finish normally until all submissions have returned.
        for name in ids:
            marker = root / name
            while not marker.exists() or not marker.stat().st_size:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Worker {name} did not become ready: {ids}")
                time.sleep(.02)
        expected = {job: ("running", None) for job in ids.values()}
        check_jobs(expected)

        invoke("cancel", ids["cancel"])
        replay = invoke("wait", ids["cancel"], code=130)
        assert replay == (b"out\0cancel", b"err\0cancel"), replay
        # The worker must actually be gone while its peers still hold at the gate.
        with (root / "cancel").open("rb") as marker:
            fcntl.flock(marker, fcntl.LOCK_EX | fcntl.LOCK_NB)
        expected[ids["cancel"]] = ("cancelled", 130)
        check_jobs(expected)

    for name, state, code in (("success", "done", 0), ("failure", "failed", 7)):
        replay = invoke("wait", ids[name], code=code)
        assert replay == (b"out\0" + name.encode(), b"err\0" + name.encode()), replay
        expected[ids[name]] = (state, code)
    check_jobs(expected)
