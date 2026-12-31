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

    for action in ("run", "submit"):
        invoke(action, "--provider", "local", "--dry-run", "--wait-slot", "1", "--", "probe", code=125)
    for name, binary in (("edge", ssh), ("missing", root / "absent.exe")):
        invoke("accounts", "add", name, "--provider", "ssh", "-w", "slot.invalid", "--bin", binary)
    blocked("missing")

    try:
        owner = submit("hold")
        deadline = time.monotonic() + 10
        while not calls.exists():
            if time.monotonic() >= deadline:
                raise AssertionError("fake SSH did not start")
            time.sleep(0.025)
        edge = invoke("accounts", "--json")["edge"]
        assert edge["state"] == "busy" and edge["busy"] is True, edge
        immediate = blocked("edge")
        assert immediate.get("wait_slot", 0) == 0, immediate

        # Give both detached workers a full foreground timeout to reach the slot.
        waiter = submit("cancel", "--wait-slot", "30")
        successor = submit("next", "--wait-slot", "30")
        start, before = time.monotonic(), os.times()
        expired = blocked("edge", "--wait-slot", "1")
        assert expired["wait_slot"] == 1 and time.monotonic() - start >= 0.9, expired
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
        pending = invoke("status", successor, "--json")
        assert pending["state"] == "queued" and pending["wait_slot"] == 30, pending

        # The SSH transport started. Cancellation cannot confirm the remote exit.
        cancel(owner)
        stopped = wait(owner, 125)
        assert (stopped["state"], stopped["exit"]) == ("unknown", None), stopped
        assert "started_ms" in stopped and "cancel" in stopped["message"].lower(), stopped
        done = wait(successor, 0)
        assert (done["state"], done["exit"]) == ("done", 0), done
        assert calls.read_bytes() == b"HN"
    finally:
        for job in reversed(active):
            invoke("cancel", job, code=None)
        for job in active:
            invoke("wait", job, code=None)
