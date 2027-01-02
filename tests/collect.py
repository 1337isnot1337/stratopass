"""Collect manual receipts in isolated job histories without launching a provider."""
from base64 import b64encode
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zlib


binary = Path(sys.argv[1]).resolve()
job_id = "0123456789abcdef"


def receipt(code, out, err):
    result = {"job": job_id, "exit": code, "stdout_dropped": 3, "stderr_dropped": 0}
    for name, data in (("stdout", out), ("stderr", err)):
        result[name] = b64encode(data).decode("ascii")
        result[name + "_sha256"] = sha256(data).hexdigest()
    return result


def interrupted_collection(job, initial, cli, collect):
    candidate = receipt(17, b"lost", b"old")
    # An inconsistent saved exit must survive attempted manual recovery.
    meta = job / "meta.json"
    conflict = dict(initial, exit=0)
    meta.write_text(json.dumps(conflict))
    refused = collect(candidate, 125)
    assert not refused.stdout and b"invalid job metadata" in refused.stderr, refused
    assert json.loads(meta.read_bytes()) == conflict
    meta.write_text(json.dumps(initial))

    # Fail the second replacement, after the first stream has been written.
    blocker = job / "stderr"
    blocker.mkdir()
    failed = collect(candidate, 125)
    assert not failed.stdout and b"Unable to store receipt files" in failed.stderr, failed
    blocker.rmdir()
    assert (job / "stdout").read_bytes() == b"lost"
    # Also model a crash after both files, before publishing the result.
    blocker.write_bytes(b"old")
    (job / "receipt.json").write_bytes(b"stale counts from an interrupted older collector")
    assert json.loads(cli("status", "--json").stdout) == initial
    logs = cli("logs")
    assert (logs.stdout, logs.stderr) == (b"", b""), logs

    # Model a collector holding the job lock. An open handle alone conflicts
    # with the exclusive CreateFileW on Windows. No sleeps or timing races.
    with (job / "worker.lock").open("r+b") as owner:
        if os.name != "nt":
            import fcntl
            fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        busy = collect(candidate, 125)
        assert not busy.stdout and b"job still active" in busy.stderr, busy
        cancelled = cli("cancel", "--json", expected=125)
        assert not cancelled.stdout and b"no live local worker" in cancelled.stderr, cancelled
        assert not (job / "cancel").exists()
        tail = cli("logs", "--tail", "2")
        assert (tail.stdout, tail.stderr) == (b"", b""), tail
        assert json.loads(cli("logs", "--json").stdout) == initial


def check_complete(job, cli, collect, provider, code, compact):
    out, err = bytes(range(256)) * 300, b"diagnostic\xff\x00\n"
    if compact:
        packet = dict(job=job_id, exit=code, o=b64encode(out).decode("ascii"), od=0,
                      e=b64encode(err).decode("ascii"), ed=0)
        fields = "\n".join(map(str, packet.values())).encode("ascii")
        packet["h"] = b64encode(sha256(fields).digest()).decode("ascii")
    else:
        packet = dict(receipt(code, out, err), stdout_dropped=0)
        if provider == "gemini":
            packet.pop("stdout")
            packet["stdout_zlib"] = b64encode(zlib.compress(out)).decode("ascii")
    saved = json.loads(collect(packet, code).stdout)
    digest = "\n".join((job_id, str(code), sha256(out).hexdigest(), sha256(err).hexdigest()))
    assert saved["logs_sha256"] == sha256(digest.encode("ascii")).hexdigest()
    meta, stdout, stderr = (job / name for name in ("meta.json", "stdout", "stderr"))
    original = meta.read_bytes()

    def replay():
        result = cli("result", "--require-complete", expected=code)
        assert result.stdout == out and result.stderr == err

    def reject():
        result = cli("result", "--require-complete", expected=125)
        assert not result.stdout and b"log" in result.stderr and b"diagnostic" not in result.stderr

    replay()
    export = job.parent.parent / "test output 雪.bin"
    option = ("--save-stdout", export)

    def no_file():
        result = cli("result", *option, expected=125)
        assert not result.stdout and err not in result.stderr
        assert not export.exists() and not list(export.parent.glob(".sf-*"))

    if code:
        no_file()
    else:
        result = cli("result", *option)
        assert not result.stdout and not result.stderr and export.read_bytes() == out
        export.write_bytes(b"existing file")
        result = cli("result", *option, expected=125)
        assert not result.stdout and export.read_bytes() == b"existing file"
        export.unlink()
        assert not list(export.parent.glob(".sf-*"))

    # A discrepancy in either stream must stop even the first byte of stdout.
    for stream, data in ((stdout, out), (stderr, err)):
        for changed in (data[:-1], data + b"x", data[:-1] + b"x", b""):
            stream.write_bytes(changed)
            reject()
            no_file()
            assert stream.read_bytes() == changed and meta.read_bytes() == original
        stream.write_bytes(data)
    replay()
    for change in (dict(logs_sha256=None), dict(logs_sha256=0), dict(logs_sha256="0" * 64),
                   dict(exit=0 if code else 1, state="done" if code else "failed")):
        meta.write_text(json.dumps(dict(saved, **change)))
        reject()
        no_file()
    # Older records have no checksum. Keep the prior checks for those records.
    del saved["logs_sha256"]
    meta.write_text(json.dumps(saved))
    replay()


def check(provider, state, code, *, stdin, compact=False, complete=False):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        store = root / "state"
        runtime = ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH")
        env = {key: os.environ[key] for key in runtime if key in os.environ}
        env.update(HOME=str(root), USERPROFILE=str(root), PATH=str(root), STRATO_STATE=str(store))

        # Let the CLI create private state and jobs directories with inheritable Windows ACLs.
        empty = subprocess.run([binary, "list", "--json"], cwd=root, env=env, timeout=5,
                               stdin=subprocess.DEVNULL, capture_output=True, check=True)
        assert json.loads(empty.stdout) == [], empty
        job = store / "jobs" / job_id
        job.mkdir(mode=0o777 if os.name == "nt" else 0o700)
        initial = dict(id=job_id, provider=provider, mode="agent", state=state, exit=None,
                       tail=100000 if complete else 4, message="Waiting for manual collection")
        (job / "meta.json").write_text(json.dumps(initial))

        def cli(action, *args, expected=0, data=b""):
            result = subprocess.run([binary, action, job_id, *args], cwd=root, env=env,
                                    input=data, capture_output=True, timeout=5)
            assert result.returncode == expected, result
            return result

        if state == "submitting":
            # A worker died after dispatch, before saving a session ID.
            (job / "worker.lock").touch()
            initial = json.loads(cli("status", "--json").stdout)
            assert initial["state"] == "unknown" and initial["exit"] is None
            assert "Do not resubmit" in initial["message"]
            assert f"stratopass collect {job_id} -" in initial["message"]

        def collect(payload, expected, *, size=0):
            data = payload if isinstance(payload, bytes) else (json.dumps(payload) + "\r\n").encode()
            data = data.ljust(size, b" ")
            if stdin:
                return cli("collect", "-", "--json", expected=expected, data=data)
            path = root / "manual “receipt” 雪.json"
            path.write_bytes(data)
            return cli("collect", path, "--json", expected=expected)

        if complete:
            check_complete(job, cli, collect, provider, code, compact)
            return

        def reject(payload, *, size=0):
            refused = collect(payload, 125, size=size)
            assert not refused.stdout and b"private-canary" not in refused.stderr, refused
            assert json.loads(cli("status", "--json").stdout) == initial
            for name in ("stdout", "stderr", "receipt.json"):
                assert not (job / name).exists(), name

        out, err = b"\x00\xff\r\n", b"E\x00\n"
        if compact:
            err = b"\x1a" + "\u201d".encode("utf-8")
            valid = dict(job=job_id, exit=code, o=b64encode(out).decode("ascii"), od=3,
                         e=b64encode(err).decode("ascii"), ed=2**63 + 7)
            checksum_input = "\n".join(map(str, valid.values())).encode("ascii")
            valid["h"] = b64encode(sha256(checksum_input).digest()).decode("ascii")
            if provider not in ("codex-agent", "claude", "grok"):
                reject(valid)
                return
            # Both tails are full, so only the checksum rules out these counts.
            reject(dict(valid, od=4))
            reject(dict(valid, ed=valid["ed"] - 1))
            if state == "submitting":
                # Interrupt recovery of the abandoned job before retrying below.
                interrupted_collection(job, initial, cli, collect)
        else:
            valid = receipt(code, out, err)
            reject(dict(valid, stderr_sha256="0" * 64))
            # The digest matches, but dropping a byte requires a full four-byte tail.
            reject(dict(valid, stderr_dropped=1))

        payload = valid
        if provider == "claude" and state == "awaiting_receipt":
            # Exercise both a Windows-style file and a binary pipe. The BOM and
            # CRLF are valid, but a complete object must not hide other bytes.
            payload = (json.dumps(valid, indent=2).replace("\n", "\r\n") + "\r\n").encode("utf-8-sig")
            reject(payload + b"\x00private-canary")
            reject(payload + b"\x1aprivate-canary")
            reject(payload.replace(b'"job"', '“job”'.encode("utf-8")))
            reject(payload.replace(b'"job"', b'"jo\x1b[31mb"'))

        padded = 4 * 1024 * 1024 if stdin or isinstance(payload, bytes) else 0
        if padded:
            # The byte limit includes the BOM and whitespace.
            reject(payload, size=padded + 1)

        accepted = json.loads(collect(payload, code, size=padded).stdout)
        assert accepted["id"] == job_id and accepted["manual"] is True, accepted
        assert accepted["state"] == ("failed" if code else "done") and accepted["exit"] == code
        assert accepted["stdout_dropped"] == 3 and "logs_sha256" not in accepted
        assert accepted["stderr_dropped"] == (valid["ed"] if compact else 0)
        assert "message" not in accepted
        legacy = job / "receipt.json"
        if compact and state == "submitting":
            assert legacy.read_bytes() == b"stale counts from an interrupted older collector"
        else:
            assert not legacy.exists()

        def check_result():
            assert json.loads(cli("status", "--json").stdout) == accepted
            logs = cli("logs")
            assert (logs.stdout, logs.stderr) == (out, err), logs

        check_result()
        # A second, independently valid receipt cannot replace a terminal result.
        collect(receipt(0 if code else 1, b"oops", b"new"), 125)
        check_result()


check("claude", "awaiting_receipt", 0, stdin=False)
check("codex-agent", "unknown", 17, stdin=True)
check("codex-agent", "unknown", 0, stdin=False, compact=True)
check("codex-agent", "unknown", 17, stdin=True, compact=True)
check("grok", "unknown", 17, stdin=True, compact=True)
check("claude", "submitting", 0, stdin=False, compact=True)
check("claude", "unknown", 0, stdin=False, compact=True)
check("claude", "awaiting_receipt", 23, stdin=True, compact=True)
check("gemini", "unknown", 0, stdin=False, compact=True)
check("codex-agent", "unknown", 0, stdin=True, compact=True, complete=True)
check("claude", "awaiting_receipt", 23, stdin=False, complete=True)
check("gemini", "unknown", 0, stdin=True, complete=True)
