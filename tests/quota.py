"""Offline POSIX checks for quota decisions before account dispatch."""
from contextlib import ExitStack
import ctypes
import fcntl
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile


cli = Path(sys.argv[1]).resolve(strict=True)
identity = "ab12cd34" * 8
changed = "cd34ef56" * 8
unidentified = dict(state="ready", busy=False, age_s=1, remaining_pct={"weekly": 50})
ready = dict(unidentified, identity=identity)

with tempfile.TemporaryDirectory(prefix="stratopass quota ") as tmp:
    root = Path(tmp).resolve()
    state = root / "state"
    trace = root / "calls"
    reply = root / "reply"
    adapter = root / "quota adapter"
    ssh = root / "fake ssh"
    env = dict(HOME=str(root), PATH=str(root), STRATO_STATE=str(state),
               STRATO_ACCOUNTS=str(root / "accounts.json"), STRATO_CONFIG=str(root / "config.json"))

    # Record every attempt, including calls with the wrong arguments or a nonzero exit.
    adapter.write_text(r'''#!/bin/sh
set -eu
root=${0%/*}
printf Q >> "$root/calls"
[ "$#" -eq 1 ] && [ "$1" = accounts ] || exit 91
if [ -n "${LIST_WITH:-}" ]; then
    cli=$LIST_WITH
    unset LIST_WITH  # Bound the test even when the adapter is called again.
    "$cli" accounts --json > "$root/nested.json"
fi
{
    IFS= read -r code
    IFS= read -r data
} < "$root/reply"
if [ -f "$root/incoming" ]; then
    /bin/mv -f "$root/incoming" "$STRATO_ACCOUNTS"
fi
printf '%s\n' "$data"
if [ "$code" != 0 ]; then printf '%s\n' "$data" >&2; fi
exit "$code"
''')
    ssh.write_text(r'''#!/bin/sh
printf S >> "${0%/*}/calls"
printf dispatched
''')
    for tool in (adapter, ssh):
        tool.chmod(0o700)

    def invoke(*args, code=0, calls=""):
        trace.write_text("")
        result = subprocess.run([cli, *args], cwd=root, env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=15)
        for digest in (identity, changed):
            assert digest.encode() not in result.stdout + result.stderr, args
        assert result.returncode == code, result
        assert trace.read_text() == calls, (args, trace.read_text(), calls)
        return result.stdout

    invoke("accounts", "quota", adapter, code=125)
    invoke("accounts", "add", "edge", "--provider", "ssh", "-w", "my-host", "--bin", ssh)
    invoke("accounts", "quota", adapter.name, code=125)
    invoke("accounts", "quota", adapter)
    run = ["run", "--account", "edge", "--json"]
    command = ["--", "echo", "offline"]
    plan = json.loads(invoke(*run, "--dry-run", *command))
    assert plan["state"] == "planned" and not list(state.rglob("meta.json")), plan

    def set_reply(rows, error=0):
        reply.write_text(f"{error}\n{json.dumps(rows)}\n")

    def check(rows, expected_state="ready", *, error=0, locked=False):
        set_reply(rows, error)
        account = json.loads(invoke("accounts", "--json", calls="Q"))["edge"]
        assert account["state"] == expected_state, account
        assert account["busy"] == (expected_state == "busy"), account
        allowed = expected_state == "ready"
        available = invoke("accounts", "--ready", calls="Q")
        full = invoke("accounts", "--brief", calls="Q")
        assert available == (full if allowed else b""), (expected_state, available, full)
        calls = "" if locked else "QS" if allowed else "Q"
        job = json.loads(invoke(*run, *command, code=0 if allowed else 125, calls=calls))
        expected = ("done", 0) if allowed else ("blocked", None)
        assert (job["state"], job["exit"]) == expected and job["account"] == "edge", job
        if allowed:
            assert invoke("logs", job["id"]) == b"dispatched"

    check({"edge": dict(ready, age_s=86400)}, "stale")
    check({"edge": dict(ready, busy=True)}, "busy")
    check({"other": ready}, "unavailable")
    check({"edge": dict(ready, remaining_pct={"weekly": 0})}, "depleted/reserved")
    # A ready-looking response is invalid when the adapter itself failed.
    check({"edge": ready}, "unavailable", error=17)
    check({"edge": unidentified})
    check({"edge": ready})

    # Two aliases share the PATH lookup. Their quota decisions stay independent
    # and the explicit launcher remains usable when the default tool vanishes.
    for name in ("one", "two"):
        invoke("accounts", "add", name, "--provider", "ssh", "-w", name)
    default = root / "ssh"
    default.symlink_to(ssh)
    set_reply(dict(edge=ready, one=ready, two=dict(ready, busy=True)))
    rows = json.loads(invoke("accounts", "--json", calls="Q"))
    brief = invoke("accounts", "--brief", calls="Q").splitlines(keepends=True)
    assert invoke("accounts", "--ready", calls="Q") == b"".join(r for r in brief if b"\tready\t" in r)
    assert [rows[key]["state"] for key in ("edge", "one", "two")] == ["ready", "ready", "busy"]
    default.unlink()
    set_reply(dict(edge=dict(ready, age_s=901), one=ready, two=ready))
    rows = json.loads(invoke("accounts", "--json", calls="Q"))
    assert rows["edge"]["state"] == "stale"
    for name in ("one", "two"):
        assert rows[name]["state"] == "unavailable"
        invoke("accounts", "remove", name)

    locks = root / "shared locks"
    locks.mkdir(mode=0o700)
    pin = ["accounts", "quota", adapter, "--pin", "--lock-dir", locks]
    config = Path(env["STRATO_ACCOUNTS"])
    before = config.read_bytes()
    set_reply({"edge": unidentified})
    invoke(*pin, code=125, calls="Q")
    assert config.read_bytes() == before

    # An editor can replace the registry without taking the CLI writer lock.
    # The adapter returns a ready reply for the old binding after the swap.
    set_reply({"edge": ready})
    rebound = json.loads(before)
    rebound["accounts"]["edge"]["workspace"] = "replacement-host"
    revoked = json.loads(before)
    del revoked["quota_command"]
    incoming = root / "incoming"
    for query, update in ((["accounts", "--brief"], rebound),
                          (["accounts", "--json"], revoked), (pin, rebound)):
        payload = json.dumps(update).encode()
        incoming.write_bytes(payload)
        incoming.chmod(0o600)
        assert invoke(*query, code=125, calls="Q") == b""
        assert config.read_bytes() == payload
        config.write_bytes(before)

    # A replacement that only changes whitespace keeps the same binding.
    incoming.write_bytes(json.dumps(json.loads(before)).encode())
    incoming.chmod(0o600)
    assert json.loads(invoke("accounts", "--json", calls="Q"))["edge"]["state"] == "ready"

    # Pinning and inventory have no job. A caller's cancel file is unrelated.
    cancel = root / "cancel"
    cancel.write_text("unrelated")
    set_reply({"edge": ready})
    invoke(*pin, calls="Q")
    assert json.loads(invoke("accounts", "--json", calls="Q"))["edge"]["state"] == "ready"
    assert cancel.read_text() == "unrelated"
    cancel.unlink()

    pinned = config.read_bytes()
    for update in (dict(ready, identity=changed), dict(ready, age_s=901)):
        set_reply({"edge": update})
        invoke(*pin, code=125, calls="Q")
        assert config.read_bytes() == pinned
    check({"edge": dict(ready, identity=changed)}, "identity-changed")
    invoke("accounts", calls="Q")
    invoke("accounts", "--brief", calls="Q")
    assert json.loads(invoke(*run, "--dry-run", *command))["state"] == "planned"
    check({"edge": unidentified}, "identity-changed")
    check({"edge": ready})

    # A concurrent listing holds each alias and identity lock in shared mode.
    with ExitStack() as held:
        for directory in (root / ".slots", locks):
            for path in [directory / "edge.lock", *directory.glob(".pin-*.lock")]:
                reader = held.enter_context(path.open("r+b"))
                fcntl.flock(reader, fcntl.LOCK_SH | fcntl.LOCK_NB)
        assert json.loads(invoke("accounts", "--json", calls="Q"))["edge"]["state"] == "ready"
        assert json.loads(invoke(*run, *command, code=125))["state"] == "blocked"

    # Inventory still checks quota, but a contended slot blocks dispatch before the adapter.
    with (locks / "edge.lock").open("r+b") as slot:
        fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
        check({"edge": ready}, "busy", locked=True)
    check({"edge": ready})

    # Watch the private lock directory before launch so even a fast first
    # attempt is observable. kqueue on BSD/macOS, inotify on Linux.
    def watch_locks(stack):
        if hasattr(select, "kqueue"):
            fd = os.open(locks, os.O_RDONLY)
            stack.callback(os.close, fd)
            queue = select.kqueue()
            stack.callback(queue.close)
            change = select.kevent(fd, filter=select.KQ_FILTER_VNODE, flags=select.KQ_EV_ADD,
                                   fflags=select.KQ_NOTE_WRITE)
            queue.control([change], 0)
            return queue
        libc = ctypes.CDLL(None)
        fd = libc.inotify_init1(os.O_CLOEXEC)
        assert fd >= 0
        stack.callback(os.close, fd)
        watch = libc.inotify_add_watch(fd, os.fsencode(locks), 0x100)  # IN_CREATE
        assert watch >= 0
        return fd

    def contended(args, update):
        trace.write_text("")
        shared = locks / "edge.lock"
        shared.unlink()
        identity_lock, = locks.glob(".pin-*.lock")
        with ExitStack() as held:
            slot = held.enter_context(identity_lock.open("r+b"))
            fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
            watch = watch_locks(held)
            with subprocess.Popen([cli, *args], cwd=root, env=env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE) as worker:
                try:
                    # The worker creates the shared alias while holding its local
                    # alias. Acquiring the latter proves it dropped the partial claim.
                    events, _, _ = select.select([watch, worker.stdout], [], [], 5)
                    assert events == [watch] and shared.exists(), "no contended slot attempt"
                    local = held.enter_context((root / ".slots" / "edge.lock").open("r+b"))
                    fcntl.flock(local, fcntl.LOCK_EX)
                    # A legacy dispatcher using only NAME.lock must also be able to proceed.
                    legacy = held.enter_context(shared.open("r+b"))
                    fcntl.flock(legacy, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    assert trace.read_bytes() == b""
                    update()
                    held.close()
                    out, err = worker.communicate(timeout=15)
                finally:
                    if worker.returncode is None:
                        worker.kill()
        config.write_bytes(pinned)
        assert not err, err
        return worker.returncode, json.loads(out)

    def queued(calls, *, edit=None, row=ready, error=0):
        allowed = calls == "QS"
        set_reply({"edge": dict(ready, age_s=901) if allowed else ready})

        def update():
            if edit:
                registry = json.loads(pinned)
                registry["accounts"]["edge"].update(edit)
                config.write_text(json.dumps(registry))
            set_reply({"edge": row}, error)

        code, job = contended([*run, "--wait-slot", "10", *command], update)
        assert trace.read_text() == calls and code == (0 if allowed else 125), job
        expected = ("done", 0) if allowed else ("blocked", None)
        assert (job["state"], job["exit"]) == expected and job["account"] == "edge", job
        assert ("started_ms" in job) == allowed and "slot busy" not in job.get("message", ""), job

    queued("", edit={"workspace": "new-host"})
    queued("", edit={"disabled": True})
    queued("", edit={"identity": changed})
    queued("Q", row=dict(ready, identity=changed))
    queued("Q", row=dict(ready, age_s=901))
    queued("Q", row=dict(ready, busy=True))
    queued("Q", error=17)
    queued("QS")

    # The first row waits after all three have passed preflight. The profile
    # and account share a name but their bindings must remain independent.
    manifest = root / "batch.json"
    account = ["--account", "edge", "--wait-slot", "10", *command]
    manifest.write_text(json.dumps([account, account, ["--profile", "edge", *command]]))
    batch = ["batch", manifest, "--jobs", "1", "--json"]
    profiles = Path(env["STRATO_CONFIG"])

    def set_profile(cwd):
        profile = dict(provider="ssh", workspace="profile-host", bin=str(ssh), cwd=cwd)
        profiles.write_text(json.dumps({"profiles": {"edge": profile}}))
        profiles.chmod(0o600)

    set_profile("before")
    assert invoke("batch", manifest, "--check") == b"planned\t3\n"
    code, jobs = contended(batch, lambda: set_profile("after"))
    # Exactly one fresh quota check per account dispatch. No job for the changed profile.
    assert code == 125 and trace.read_text() == "QSQS", jobs
    assert [job["state"] for job in jobs] == ["done", "done", "blocked"], jobs
    assert "id" not in jobs[2], jobs

    # Either policy change must block both account rows before any adapter runs.
    new_locks = root / "replacement locks"
    new_locks.mkdir(mode=0o700)
    new_adapter = root / "replacement adapter"
    new_adapter.write_bytes(adapter.read_bytes())
    new_adapter.chmod(0o700)
    for field, replacement in (("quota_lock_dir", new_locks), ("quota_command", new_adapter)):
        registry = json.loads(pinned)
        registry[field] = str(replacement)
        code, jobs = contended(batch, lambda: config.write_text(json.dumps(registry)))
        assert code == 125 and trace.read_text() == "S", (field, jobs)
        assert [job["state"] for job in jobs] == ["blocked", "blocked", "done"], jobs
        assert jobs[0]["wait_slot"] == 10 and "started_ms" not in jobs[0] and "id" not in jobs[1], jobs
        assert not any(new_locks.iterdir())

    invoke("list", "--json")
    for meta in state.rglob("meta.json"):
        raw = meta.read_bytes()
        for digest in (identity, changed):
            assert digest.encode() not in raw

    invoke("accounts", "quota", "off")
    assert json.loads(invoke("accounts", "--json"))["edge"]["state"] == "ready"
    assert json.loads(invoke(*run, *command, calls="S"))["state"] == "done"

    # A legal filename can still be unreadable by the registry's path validator.
    bad_command, bad_locks = root / "quota\nadapter", root / "locks\r"
    bad_command.symlink_to(adapter)
    bad_locks.mkdir(mode=0o700)
    before = config.read_bytes()
    invoke("accounts", "quota", bad_command, "--pin", code=125)
    invoke("accounts", "quota", adapter, "--lock-dir", bad_locks, code=125)
    assert config.read_bytes() == before

    # A same-basename adapter may consult the CLI through a different symlink.
    # Nested inventory must fail closed without invoking the adapter again.
    tool, nested = root / cli.name, root / "other name"
    tool.symlink_to(adapter)
    nested.symlink_to(cli)
    invoke("accounts", "quota", tool)
    env["LIST_WITH"] = str(nested)
    set_reply({"edge": ready})
    invoke("accounts", "quota", tool, "--pin", calls="Q")
    del env["LIST_WITH"]
    assert json.loads((root / "nested.json").read_bytes())["edge"]["state"] == "unavailable"

    # Registration must not probe the adapter. Pinning still checks every alias.
    invoke("accounts", "add", "spare", "--provider", "ssh", "-w", "other", "--bin", ssh)
    invoke("accounts", "disable", "spare")
    before = config.read_bytes()
    disabled = dict(ready, state="disabled", age_s=900)
    for status, age in (("disabled", 901), ("busy", None), ("unavailable", -1)):
        set_reply(dict(edge=ready, spare=dict(ready, state=status, age_s=age)))
        invoke(*pin, code=125, calls="Q")
        assert config.read_bytes() == before
    set_reply(dict(edge=ready, spare=disabled))
    invoke(*pin, calls="Q")
    saved = config.read_bytes()
    spare = json.loads(saved)["accounts"]["spare"]
    assert spare["disabled"] and spare["identity"] == identity
    # Recheck even an identical request. Neither a failed probe nor subsequent
    # identity drift on a disabled alias may replace the last committed pins.
    invoke(*pin, calls="Q")
    assert config.read_bytes() == saved
    for row, error in ((disabled, 17), (dict(disabled, identity=changed), 0)):
        set_reply(dict(edge=ready, spare=row), error)
        invoke(*pin, code=125, calls="Q")
        assert config.read_bytes() == saved

    for name in ("edge", "spare"):
        invoke("accounts", "remove", name)
    assert json.loads(invoke("accounts", "--json")) == {}
    invoke("accounts", "quota", "off")
    assert json.loads(config.read_bytes()) == {"accounts": {}}
    invoke("accounts", "add", "edge", "--provider", "ssh", "-w", "my-host", "--bin", ssh)
    assert not json.loads(invoke("accounts", "--json"))["edge"]["quota_checked"]
