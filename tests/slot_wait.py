"""Offline contention, deadlines and cancellation for a named SSH account."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


cli, ssh = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
with tempfile.TemporaryDirectory(prefix="stratopass slot ") as tmp:
    root = Path(tmp).resolve()
    runtime = ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH")
    env = {key: os.environ[key] for key in runtime if key in os.environ}
    env.update(HOME=tmp, USERPROFILE=tmp, PATH=tmp, TEMP=tmp, TMP=tmp, TMPDIR=tmp,
               STRATO_STATE=str(root / "state"), STRATO_ACCOUNTS=str(root / "accounts.json"),
               STRATO_CONFIG=str(root / "config.json"))
    calls = root / "calls"
    active = []

    def invoke(*args, code=0):
        result = subprocess.run([cli, *args], cwd=root, env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=10)
        if code is not None:
            assert result.returncode == code, result
            if result.stdout:
                return json.loads(result.stdout)

    def submit(program, *options):
        job = invoke("submit", "--account", "edge", *options, "--json", "--", program)
        active.append(job["id"])
        return job["id"]

    def wait(job, code):
        result = invoke("wait", job, "--json", code=code)
        active.remove(job)
        return result

    def cancel(job):
        request = invoke("cancel", job, "--json")
        assert request["cancel_requested"] is True, request
        return request

    def blocked(account, *options):
        item = invoke("run", "--account", account, *options, "--json", "--", "probe", code=125)
        assert item["state"] == "blocked" and item["exit"] is None and "started_ms" not in item, item
        assert ("busy" in item["message"].lower()) == (account == "edge"), item
        return item

    def until(condition, message):
        deadline = time.monotonic() + 10
        while not condition():
            if time.monotonic() >= deadline:
                raise AssertionError(message)
            time.sleep(0.025)

    def registered(count):
        queue = root / ".slots" / ".wait-edge"
        try:
            until(lambda: len(list(queue.glob("*.wait"))) == count, f"expected {count} waiters")
        except AssertionError as error:
            states = [invoke("status", job, "--json")["state"] for job in active]
            raise AssertionError(str(error), len(list(queue.glob("*.wait"))), states) from error

    def windows_cleanup():
        import ctypes
        from ctypes import wintypes as win
        system = ctypes.WinDLL("kernel32", use_last_error=True)
        create = system.CreateFileW
        create.argtypes = (win.LPCWSTR, win.DWORD, win.DWORD, win.LPVOID, win.DWORD, win.DWORD, win.HANDLE)
        create.restype = win.HANDLE
        close = system.CloseHandle
        close.argtypes = (win.HANDLE,)
        close.restype = win.BOOL

        # A terminated worker cannot run a destructor. Its marker must still
        # disappear without needing a later job or an inventory scan.
        owner = submit("hold")
        until(lambda: calls.read_bytes().endswith(b"H"), "Windows owner did not start")
        with subprocess.Popen([cli, "run", "--account", "edge", "--wait-slot", "30", "--", "lost"],
                              cwd=root, env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as child:
            try:
                registered(1)
            finally:
                child.kill()
                child.wait(timeout=5)
        registered(0)

        # Keep a predecessor open across DeleteFile. An observer opening it
        # during this interval may see ERROR_ACCESS_DENIED until CloseHandle.
        path = root / ".slots" / ".wait-edge" / ("a" * 64 + ".wait")
        handle = create(str(path), 0x80000000, 4, None, 1, 0, None)  # READ, SHARE_DELETE, CREATE_NEW
        if handle == win.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            next_job = submit("next", "--wait-slot", "30")
            registered(2)
            path.unlink()
            blocked("edge", "--wait-slot", "1")
            assert invoke("status", next_job, "--json")["state"] == "queued"
        finally:
            close(handle)
        cancel(owner)
        wait(owner, 125)
        assert wait(next_job, 0)["state"] == "done"
        registered(0)

    for action in ("run", "submit"):
        invoke(action, "--provider", "local", "--dry-run", "--wait-slot", "1", "--", "probe", code=125)
    for name, binary in (("edge", ssh), ("missing", root / "absent.exe")):
        invoke("accounts", "add", name, "--provider", "ssh", "-w", "slot.invalid", "--bin", binary)
    blocked("missing")

    try:
        owner = submit("hold")
        until(calls.exists, "fake SSH did not start")
        edge = invoke("accounts", "--json")["edge"]
        assert edge["state"] == "busy" and edge["busy"] is True, edge
        assert "slot_waiters" not in edge
        active_now = invoke("health", "--account", "edge", "--json")
        assert "account_queue" not in active_now
        owner_info = active_now["account_in_flight"]["edge"]
        assert owner_info["jobs"] == 1 and owner_info["oldest_ms"] >= 0
        immediate = blocked("edge")
        assert immediate.get("wait_slot", 0) == 0, immediate
        assert "slot_wait_ms" not in immediate, immediate

        # Wait for registration, since a detached worker may start out of order.
        waiter = submit("cancel", "--wait-slot", "30")
        registered(1)
        successor = submit("next", "--wait-slot", "30")
        registered(2)
        # A crashed waiter can leave a marker without its lock. A filename
        # count would report a third job here.
        stale = root / ".slots" / ".wait-edge" / ("f" * 64 + ".wait")
        stale.touch(exist_ok=False)
        until(lambda: invoke("accounts", "--json")["edge"].get("slot_waiters") == 2,
              "missing registered account waiters")
        assert not stale.exists()
        brief = subprocess.check_output([cli, "accounts", "--brief"], env=env, cwd=root, timeout=5)
        assert any(line.startswith(b"edge\tssh\tbusy\t") and line.endswith(b"\twaiting=2")
                   for line in brief.splitlines()), brief
        occupied = invoke("health", "--account", "edge", "--json")
        assert occupied["account_queue"]["edge"]["jobs"] == 2
        assert occupied["account_in_flight"]["edge"]["jobs"] == 1
        start, before = time.monotonic(), os.times()
        expired = blocked("edge", "--wait-slot", "1")
        assert expired["wait_slot"] == 1 and time.monotonic() - start >= 0.9, expired
        assert expired["slot_wait_ms"] >= 900, expired
        registered(2)
        if os.name == "posix":
            after = os.times()
            cpu = (after.children_user - before.children_user +
                   after.children_system - before.children_system)
            assert cpu < 0.5, f"slot wait used {cpu:.3f} CPU seconds"

        request = cancel(waiter)
        assert request["state"] == "queued", request
        result = wait(waiter, 130)
        assert (result["state"], result["exit"]) == ("cancelled", 130), result
        assert "started_ms" not in result and calls.read_bytes() == b"H", result
        assert result["slot_wait_ms"] > 0, result
        registered(1)
        assert invoke("accounts", "--json")["edge"]["slot_waiters"] == 1
        pending = invoke("status", successor, "--json")
        assert pending["state"] == "queued" and pending["wait_slot"] == 30, pending
        assert "slot_wait_ms" not in pending, pending
        backlog = invoke("health", "--json", "--account", "edge")
        assert backlog["overall"]["active"] == 2, backlog
        assert backlog["account_queue"]["edge"]["jobs"] == 1, backlog
        assert backlog["account_queue"]["edge"]["oldest_ms"] >= 900, backlog

        # The SSH transport started. Cancellation cannot confirm the remote exit.
        cancel(owner)
        stopped = wait(owner, 125)
        assert (stopped["state"], stopped["exit"]) == ("unknown", None), stopped
        assert "started_ms" in stopped and "cancel" in stopped["message"].lower(), stopped
        done = wait(successor, 0)
        assert (done["state"], done["exit"]) == ("done", 0), done
        assert done["slot_wait_ms"] > 0, done
        free = invoke("run", "--account", "edge", "--wait-slot", "30", "--json", "--", "next")
        assert free["slot_wait_ms"] == 0 and calls.read_bytes() == b"HNN", free
        finished = invoke("health", "--json", "--account", "edge")
        assert "account_queue" not in finished, finished
        waits = finished["account_slot_wait_ms"]["edge"]
        assert waits["known"] == 4 and waits["unknown"] == 0, waits
        assert waits["total"] == sum(job["slot_wait_ms"] for job in (expired, result, done, free)), waits
        registered(0)

        # Cancelling a middle waiter must preserve the order of the survivors.
        owner = submit("hold")
        until(lambda: calls.read_bytes() == b"HNNH", "second owner did not start")
        first = submit("next", "--wait-slot", "30")
        registered(1)
        middle = submit("cancel", "--wait-slot", "30")
        registered(2)
        last = submit("last", "--wait-slot", "30")
        registered(3)
        cancel(middle)
        assert wait(middle, 130)["state"] == "cancelled"
        registered(2)
        cancel(owner)
        wait(owner, 125)
        assert wait(first, 0)["state"] == "done"
        assert wait(last, 0)["state"] == "done"
        assert calls.read_bytes() == b"HNNHNX"
        registered(0)
        edge = invoke("accounts", "--json")["edge"]
        assert edge["busy"] is False and "slot_waiters" not in edge, edge
        if os.name == "nt":
            windows_cleanup()
            assert calls.read_bytes() == b"HNNHNXHN"

        assert "account_in_flight" not in invoke("health", "--account", "edge", "--json")

        # Adjacent rows target the same account. The second worker must reach
        # the other alias before the first command can finish.
        invoke("accounts", "add", "peer", "--provider", "ssh", "-w", "slot.invalid", "--bin", ssh)
        manifest = root / "batch.json"
        rows = [["--account", "edge", "--", "first"],
                ["--account", "edge", "--", "after-first"],
                ["--tail", "8", "--account", "peer", "--", "peer"],
                ["--account", "peer", "--wait-slot", "1", "--", "after-peer"]]
        options = ["batch", manifest, "--jobs", "2", "--one-per-account"]
        before = calls.read_bytes()
        manifest.write_text(json.dumps(rows + [["--account", "absent", "--", "probe"]]))
        invoke(*options, code=125)
        manifest.write_text(json.dumps(rows))
        invoke(*options, "--one-per-account", code=125)
        plans = invoke(*options, "--dry-run", "--json")
        assert [row["account"] for row in plans] == ["edge", "edge", "peer", "peer"]
        assert not (root / "first.ready").exists() and not (root / "peer.ready").exists()
        assert calls.read_bytes() == before
        jobs = invoke(*options, "--json", code=17)
        assert [job["exit"] for job in jobs] == [17, 0, 19, 0], jobs
        assert [job["account"] for job in jobs] == ["edge", "edge", "peer", "peer"]
        assert len({job["id"] for job in jobs}) == 4 and calls.read_bytes() == before
        for name in ("first.ready", "peer.ready", "first.done", "peer.done"):
            assert (root / name).read_bytes() == b"x"

        # A different process still owns the account. Do not send either
        # blocked row to the idle peer or start it on the occupied account.
        owner = submit("hold")
        until(lambda: calls.read_bytes() == before + b"H", "external owner did not start")
        manifest.write_text(json.dumps([
            ["--account", "edge", "--", "probe"],
            ["--account", "edge", "--wait-slot", "1", "--", "probe"],
            ["--account", "peer", "--", "next"]]))
        jobs = invoke(*options, "--json", code=125)
        assert [job["state"] for job in jobs] == ["blocked", "blocked", "done"], jobs
        assert [job["account"] for job in jobs] == ["edge", "edge", "peer"]
        assert jobs[1]["slot_wait_ms"] >= 900 and calls.read_bytes() == before + b"HN"
        assert invoke("accounts", "--json")["edge"]["busy"] is True
        cancel(owner)
        wait(owner, 125)
        registered(0)
    finally:
        for job in reversed(active):
            invoke("cancel", job, code=None)
        for job in active:
            invoke("wait", job, code=None)
