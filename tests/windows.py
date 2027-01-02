"""Offline native Windows CLI checks. Pass the absolute path to stratopass.exe."""

import ctypes
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time


cli = Path(sys.argv[1]).resolve(strict=True)
local = ["--provider", "local", "--", sys.executable, "-I", "-c"]

with tempfile.TemporaryDirectory(prefix="stratopass win ") as tmp:
    root = Path(tmp)
    store = root / "job state 雪"
    env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT")
           if key in os.environ}
    env.update(HOME=tmp, USERPROFILE=tmp, APPDATA=tmp, LOCALAPPDATA=tmp, TEMP=tmp, TMP=tmp,
               STRATO_STATE=str(store), STRATO_CONFIG=str(root / "config.json"))

    def invoke(*args, code=0, data=None):
        result = subprocess.run([cli, *args], cwd=root, env=env, input=data,
                                stdin=subprocess.DEVNULL if data is None else None,
                                capture_output=True, timeout=15)
        assert result.returncode == code, result
        return result.stdout, result.stderr

    def metadata(*args, code=0, data=None):
        out, err = invoke(*args, code=code, data=data)
        assert not err, err
        return json.loads(out)

    plan = metadata("run", "--provider", "codex", "-w", "offline.invalid",
                    "--dry-run", "--json", "--", "echo", "test")
    assert (plan["provider"], plan["workspace"], plan["state"]) == (
        "codex", "offline.invalid", "planned"), plan
    assert not list(store.rglob("*.json"))
    invoke("run", "--provider", "local", "--", code=125)

    # Exercise Windows quote/backslash rules, empty arguments and cmd.exe metacharacters.
    literal = ["", "two words", 'a"b', r'one\"two', "space at end\\", "%STRATO_STATE%",
               "a&b|c^d", "--json", "--", ""]
    echo = "import sys;sys.stdout.buffer.write(b'\\0'.join(s.encode() for s in sys.argv[1:]))"
    expected = b"\0".join(s.encode() for s in literal)
    assert invoke("run", *local, echo, *literal) == (expected, b"")
    assert store.is_dir()

    # Check both the direct command line and the detached worker's JSON handoff.
    folder = root / "作業 🧭"
    folder.mkdir()
    utf8_args = ["café", "cafe\u0301", '雪 "☃" 🚀', "путь с пробелом\\"]
    utf8_probe = r"""
import os, sys
sys.stdout.buffer.write(b"\0".join(arg.encode("utf-8") for arg in sys.argv[1:]))
sys.stderr.buffer.write(os.path.basename(os.getcwd()).encode("utf-8"))
"""
    utf8_command = ["--cwd", folder, "--timeout", "10", *local, utf8_probe, *utf8_args]
    utf8_streams = (b"\0".join(arg.encode("utf-8") for arg in utf8_args), folder.name.encode("utf-8"))
    assert invoke("run", *utf8_command) == utf8_streams
    utf8_job = metadata("submit", "--json", *utf8_command)
    assert invoke("wait", utf8_job["id"]) == utf8_streams
    assert invoke("result", utf8_job["id"], "--require-complete") == utf8_streams

    # LF, CRLF and Ctrl-Z must survive the Windows CRT and log replay verbatim.
    binary = r"""
import sys
sys.stdout.buffer.write(b'\x00\xff\n\x1aout')
sys.stderr.buffer.write(b'\x80\r\n\x00err\n')
sys.exit(7)
"""
    streams = (b"\x00\xff\n\x1aout", b"\x80\r\n\x00err\n")
    job = metadata("run", "--json", *local, binary, code=7)
    assert (job["state"], job["exit"]) == ("failed", 7), job
    status = metadata("status", job["id"], "--json")
    assert (status["id"], status["state"], status["exit"]) == (job["id"], "failed", 7), status
    assert invoke("status", job["id"], "--brief") == (b"failed\t7\n", b"")
    assert invoke("result", job["id"], "--brief", code=7) == (b"failed\t7\n", b"")
    assert invoke("result", job["id"], code=7) == streams
    assert invoke("logs", job["id"]) == streams

    # Strict replay must validate both streams before writing any program bytes.
    complete = ("result", job["id"], "--require-complete")
    assert invoke(*complete, code=7) == streams
    out, err = invoke(*complete, "--json", code=125)
    assert not out and err, (out, err)
    meta = store / "jobs" / job["id"] / "meta.json"
    for stdout_dropped, stderr_dropped in ((1, 0), (0, 1)):
        saved = dict(job, stdout_dropped=stdout_dropped, stderr_dropped=stderr_dropped)
        meta.write_text(json.dumps(saved), encoding="utf-8")
        out, err = invoke(*complete, code=125)
        assert not out and streams[1] not in err, (out, err)
        assert invoke("result", job["id"], code=7) == streams

    # Use the successful job with untouched metadata to isolate a missing second file.
    (store / "jobs" / utf8_job["id"] / "stderr").unlink()
    assert invoke("result", utf8_job["id"], "--brief") == (b"done\t0\n", b"")
    out, err = invoke("result", utf8_job["id"], "--require-complete", code=125)
    assert not out and err, (out, err)

    # The detached worker must retain its lock after the submitter closes its
    # handles. Check both process exit propagation and byte-for-byte replay.
    submitted = metadata("submit", "--json", "--timeout", "10", *local, echo, *literal)
    done = metadata("wait", submitted["id"], "--json")
    assert (done["id"], done["state"], done["exit"]) == (submitted["id"], "done", 0), done
    assert invoke("result", submitted["id"]) == (expected, b"")

    queued = metadata("submit", "--json", "--timeout", "10", *local, binary)
    assert (queued["state"], queued["exit"]) == ("queued", None), queued
    job_id = queued["id"]
    assert invoke("wait", job_id, code=7) == streams
    failed = metadata("status", job_id, "--json")
    assert (failed["id"], failed["state"], failed["exit"]) == (job_id, "failed", 7), failed
    assert invoke("logs", job_id) == streams

    # An ordinary exit 130 permits strict replay of the same bytes as the cancelled job below.
    streams_130 = (b"out\x00\xff\n", b"err\x1a\r\n")
    write_streams = r"""
import sys
sys.stdout.buffer.write(b'out\x00\xff\n')
sys.stdout.buffer.flush()
sys.stderr.buffer.write(b'err\x1a\r\n')
sys.stderr.buffer.flush()
"""
    exited = metadata("run", "--json", *local, write_streams + "sys.exit(130)", code=130)
    assert (exited["state"], exited["exit"]) == ("failed", 130), exited
    assert invoke("result", exited["id"], "--require-complete", code=130) == streams_130

    # Signal a per-test Windows event after both writes. Cancelling a queued
    # job alone would miss a broken lock handoff or process termination.
    hold = write_streams + r"""
import ctypes, time
kernel = ctypes.windll.kernel32
kernel.OpenEventW.restype = ctypes.c_void_p
event = ctypes.c_void_p(kernel.OpenEventW(2, False, sys.argv[1]))  # EVENT_MODIFY_STATE
if not event or not kernel.SetEvent(event):
    raise ctypes.WinError()
kernel.CloseHandle(event)
time.sleep(30)
"""
    kernel = ctypes.windll.kernel32
    kernel.CreateEventW.restype = ctypes.c_void_p
    ready = ctypes.c_void_p(kernel.CreateEventW(None, True, False, root.name))
    if not ready:
        raise ctypes.WinError()
    try:
        pending = metadata("submit", "--json", "--timeout", "25", "--stdin", "-", *local,
                           hold, root.name, data=b"unread" * 16384)
        active_id = pending["id"]
        try:
            if kernel.WaitForSingleObject(ready, 8000) != 0:
                raise TimeoutError(f"Worker did not signal readiness: {active_id}")
            running = metadata("status", active_id, "--json")
            assert (running["state"], running["exit"]) == ("running", None), running

            # A second writer must lose to the detached worker's inherited lock.
            # Exit 125 alone would also match a rejected receipt for a local job.
            out, err = invoke("collect", active_id, "-", code=125)
            assert not out and b"job still active" in err, (out, err)
            assert metadata("status", active_id, "--json") == running
        finally:
            # Hold an ordinary reader without FILE_SHARE_DELETE through the
            # first attempted publication of the cancelled worker's final state.
            job_dir = store / "jobs" / active_id
            with (job_dir / "meta.json").open("rb") as reader:
                request = metadata("cancel", active_id, "--json")
                deadline = time.monotonic() + 4
                while not any(job_dir.glob(".sf-*")):
                    if time.monotonic() >= deadline:
                        raise AssertionError("worker did not stage the final metadata")
                    time.sleep(0.002)
                time.sleep(0.025)
                assert json.load(reader)["state"] == "running"
            cancelled = metadata("wait", active_id, "--json", code=130)
        assert request["cancel_requested"] is True, request
        assert not (job_dir / "stdin").exists() and not (job_dir / "request").exists()
        assert (cancelled["id"], cancelled["state"], cancelled["exit"]) == (
            active_id, "cancelled", 130), cancelled
        out, err = invoke("result", active_id, "--require-complete", code=125)
        assert not out and b"complete job output unavailable" in err and streams_130[1] not in err, (out, err)
        assert invoke("result", active_id, code=130) == streams_130
        assert invoke("logs", active_id) == streams_130
    finally:
        kernel.CloseHandle(ready)

    manifest = root / "batch jobs.json"
    rows = [[*local, "raise SystemExit(9)"], [*local, echo, *literal], [*local, "raise SystemExit(3)"]]
    manifest.write_text(json.dumps(rows), encoding="utf-8")
    jobs = metadata("batch", manifest, "--jobs", "2", "--json", code=9)
    assert [(j["state"], j["exit"]) for j in jobs] == [
        ("failed", 9), ("done", 0), ("failed", 3)], jobs
    assert invoke("result", jobs[1]["id"]) == (expected, b"")

    timed = metadata("run", "--json", "--timeout", "1", "--stdin", "-", *local,
                     "import time;time.sleep(8)", code=124, data=b"unread" * 16384)
    assert (timed["state"], timed["exit"]) == ("failed", 124), timed

    # The installer accepts padding outside a quoted PATH entry. Exercise both
    # detection and launch offline. A process PATH is not a shell expression.
    shutil.copyfile(cli, folder / "dock.exe")

    def dock_installed():
        return next(row["installed"] for row in metadata("doctor", "--json") if row["provider"] == "dock")

    env["PATH"] = rf"%PATH%;%USERPROFILE%\{folder.name}"
    assert not dock_installed()
    env["PATH"] += f';  "{folder}"  '
    assert dock_installed()
    assert invoke("run", "--provider", "local", "--", "dock", "--version") == invoke("--version")
    shutil.copyfile(cli, folder / "tool3.12.exe")
    assert invoke("run", "--provider", "local", "--", "tool3.12", "--version") == invoke("--version")
    _, err = invoke("run", "--provider", "dock", "-w", "test", "--dry-run", "--stdin", "-", "--", "cat",
                    code=125, data=os.urandom(40000))
    assert b"28 KiB" in err, err

    # Use the Python installation selected by CTest without relying on sh.exe.
    env["PATH"] = str(Path(sys.executable).parent)
    source = r"""# private-python-source
import os, sys
if sys.stdin.buffer.read(1):
    raise SystemExit(91)
sys.stdout.buffer.write("雪".encode() + b"\0\xff\x1a\n" + b"\0".join(arg.encode() for arg in sys.argv[1:]))
sys.stderr.buffer.write(b"\x80\r\n\0err" + os.path.basename(os.getcwd()).encode())
raise SystemExit(23)
""".replace("\n", "\r\n").encode()
    script = root / "source file 雪.py"
    script.write_bytes(source)
    prior = set((store / "jobs").iterdir())
    for first, second in (("--python", "--script"), ("--script", "--python")):
        out, err = invoke("run", "--provider", "local", first, script.name, second, script.name, code=125)
        assert not out and b"choose --python or --script" in err, (out, err)

    # Text-mode input would stop at Ctrl-Z and hide the invalid byte.
    invalid = root / "invalid.py"
    nul = b"pass\r\n# \x1a\0\r\n"
    invalid.write_bytes(nul)
    for name, data in ((invalid.name, None), ("-", nul)):
        out, err = invoke("submit", "--provider", "local", "--python", name, data=data, code=125)
        assert not out and b"NUL in script" in err, (out, err)
    for kind in ("--python", "--script"):
        out, err = invoke("submit", "--provider", "local", kind, "-", "--stdin", "-", data=source, code=125)
        assert not out and b"--stdin" in err, (out, err)
    assert set((store / "jobs").iterdir()) == prior

    arguments = [*literal, *utf8_args, "--python", ""]
    py_streams = ("雪".encode() + b"\0\xff\x1a\n" + b"\0".join(arg.encode() for arg in arguments),
                  b"\x80\r\n\0err" + folder.name.encode())
    for name, data in ((script.name, None), ("-", source)):
        command = ["--provider", "local", "--cwd", folder, "--python", name, "--", *arguments]
        prior = set((store / "jobs").iterdir())
        assert invoke("run", *command, data=data, code=23) == py_streams
        [direct] = set((store / "jobs").iterdir()) - prior

        queued = metadata("submit", "--json", *command, data=data)
        assert queued["state"] == "queued" and queued["python_script"] is True, queued
        assert invoke("wait", queued["id"], code=23) == py_streams
        for job_id in (direct.name, queued["id"]):
            status = metadata("status", job_id, "--json")
            assert status["script"] is True and status["python_script"] is True, status
            assert (status["state"], status["exit"], status["argc"]) == ("failed", 23, len(arguments)), status
            directory = store / "jobs" / job_id
            assert not (directory / "script").exists() and not (directory / "request").exists()
            assert b"private-python-source" not in (directory / "meta.json").read_bytes()
        assert script.read_bytes() == source

    # Cross the 64 KiB pipe boundary and read to EOF. The worker must remove its
    # private input before launching Python, even when the source is also staged.
    payload = b"\r\n\x1a" + bytes(range(256)) * 256
    input_file = root / "input 雪.bin"
    input_file.write_bytes(payload)
    script.write_text(echo + """
from pathlib import Path
assert not Path(__file__).with_name("stdin").exists()
sys.stderr.buffer.write(sys.stdin.buffer.read())
""", encoding="utf-8")
    expected = (utf8_streams[0], payload)
    for name, data in ((input_file.name, None), ("-", payload)):
        command = ["--provider", "local", "--timeout", "10", "--cwd", folder, "--python", script.name,
                   "--stdin", name, "--", *utf8_args]
        assert invoke("run", *command, data=data) == expected
        queued = metadata("submit", "--json", *command, data=data)
        assert invoke("wait", queued["id"]) == expected

    # An abandoned worker can leave private input locked by an ordinary reader.
    orphan = store / "jobs" / "deaddeaddeaddead"
    orphan.mkdir()
    (orphan / "worker.lock").touch()
    record = dict(id=orphan.name, state="queued", provider="local", exit=None)
    (orphan / "meta.json").write_text(json.dumps(record), encoding="utf-8")
    for name in ("script", "request", "stdin"):
        (orphan / name).write_bytes(payload)
    with (orphan / "stdin").open("rb"):  # No FILE_SHARE_DELETE
        pending = metadata("status", orphan.name, "--json")
        assert pending["state"] == "unknown" and pending.pop("input_cleanup_pending") is True
        assert not (orphan / "script").exists() and not (orphan / "request").exists()
    assert metadata("status", orphan.name, "--json") == pending
    assert not (orphan / "stdin").exists()
