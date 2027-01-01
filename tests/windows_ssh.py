"""Offline native Windows SSH checks. Arguments are the CLI and the compiled SSH fixture."""

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import zlib


if os.name != "nt":
    sys.exit(0)

cli, fixture = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
cases = {"Success": 0, "exit254": 254, "exit255": 255, "missing": None, "disconnect": None}
with tempfile.TemporaryDirectory(prefix="stratopass ssh ") as tmp:
    root = Path(tmp).resolve()
    # Only the configured absolute path can reach the fixture, outside cwd and PATH.
    fake = root / "bin" / "offline transport.EXE"
    fake.parent.mkdir()
    shutil.copyfile(fixture, fake)
    config = root / "profiles.json"
    profiles = {name: dict(provider="ssh", workspace=name + ".invalid", bin=str(fake),
                           cwd="/work/Team's Folder", timeout=17) for name in (*cases, "script", "capture")}
    config.write_text(json.dumps({"profiles": profiles}), encoding="utf-8")
    # An accidental fallback to a bare ssh.exe must fail before any connection.
    env = dict(SYSTEMROOT=os.environ["SYSTEMROOT"], PATH=tmp, HOME=tmp, USERPROFILE=tmp,
               STRATO_STATE=str(root / "job state 雪"), STRATO_CONFIG=str(config),
               STRATO_ACCOUNTS=str(root / "accounts.json"))

    def invoke(*args, code=0, data=b"", large=False):
        child_env = dict(env, SF_TEST_LARGE_TRANSFER="1") if large else env
        result = subprocess.run([cli, *args], cwd=root, env=child_env, input=data,
                                capture_output=True, timeout=10)
        assert result.returncode == code, result
        return result.stdout, result.stderr

    for name, code in cases.items():
        out, err = invoke("run", "--json", "--profile", name, "--", "Probe", "", "two words",
                          "a'b", 'a"b', r"one\two", "%PATH%", "$(echo)", "--json", "--",
                          code=125 if code is None else code)
        assert not err, (name, err)
        job = json.loads(out)
        state = "unknown" if code is None else "failed" if code else "done"
        assert (job["state"], job["exit"]) == (state, code), job
        stderr = b"err\x80\0\r\n\x1a"
        if name != "missing":
            stderr += b"stratopass-status=255"
        streams = (b"out\0\xff\n\x1a\r\n", stderr)
        assert invoke("logs", job["id"]) == streams, job
        if code is not None:
            assert invoke("result", job["id"], code=code) == streams, job

    # Feed the original bytes through the Windows parent, detached worker and SSH.
    script = b"# Ctrl-Z \x1a after\r\n" + b"# input\r\n" * 2048 + b"exit 23\n"
    # Repeated immediate waits cover the inherited handle and the race
    # between reading the previous state and publishing the final one.
    for index in range(8):
        out, err = invoke("submit", "--json", "--profile", "script", "--script", "-",
                          "--", "two words", data=script)
        job = json.loads(out)
        assert not err and job["script"] is True
        options = ["--tail", "9"] if index % 2 else []
        assert invoke("wait", job["id"], *options, code=23) == (script[-9:] if options else script, b"")
        if options:
            assert invoke("result", job["id"], code=23) == (script, b"")
        assert not (Path(env["STRATO_STATE"]) / "jobs" / job["id"] / "script").exists()

    # A binary upload spans the wrapper, compressed script and uncompressed stdin.
    # The fixture drops the connection. Neither the attached nor the detached job
    # can claim an exit code without a receipt.
    runtime = hashlib.shake_256(b"capture input").digest(131072)
    local = root / "input.bin"
    local.write_bytes(runtime)
    record = fake.parent / "capture.bin"
    for action in ("run", "submit"):
        out, err = invoke(action, "--json", "--profile", "capture", "--capture", "64",
                          "--script", "-", "--stdin", local, data=script, code=125 if action == "run" else 0)
        if action == "submit":
            out, err = invoke("wait", json.loads(out)["id"], "--json", code=125)
        job = json.loads(out)
        assert job["state"] == "unknown" and job["exit"] is None and not err
        remote, wire = record.read_bytes().split(b"\0", 1)
        n, m = map(int, re.search(rb"\bn,m=(\d+),(\d+)\n", remote).groups())
        k = int(re.search(rb"\bk=(\d+)\n", remote).group(1))
        assert 0 < k < len(script) and m == len(runtime) and len(wire) == n + k + m
        assert zlib.decompress(wire[n:n + k]) == script and wire[n + k:] == runtime
        record.unlink()

    # The fixture checks each binary request, including the host-specific remote path.
    payload = bytes(range(256))
    expected = (hashlib.sha256(payload).hexdigest().encode() + b"\n", b"")
    source = root / "upload 雪.bin"
    source.write_bytes(payload)
    for provider in ("ssh", "codex"):
        alias, host = f"files-{provider}", f"{provider}-files.invalid"
        invoke("accounts", "add", alias, "--provider", provider, "-w", host, "--bin", fake)
        remote = f"/work/{host} file"
        dest = root / f"download {provider} 雪.bin"
        # The transport expects the large digest but receives the short upload.
        out, err = invoke("push", "--account", alias, source, remote, large=True, code=125)
        assert not out and b"SSH push unconfirmed" in err
        # A mismatched source makes the fixture exit without sending a download.
        out, err = invoke("pull", "--account", alias, remote + ".missing", dest, code=125)
        assert not out and b"SSH pull failed" in err
        assert not dest.exists() and not list(root.glob(".sf-*"))

        assert invoke("push", "--account", alias, source, remote) == expected
        # An open reader prevents the Windows dispatcher taking its exclusive handle.
        with (root / ".slots" / f"{alias}.lock").open("rb"):
            invoke("push", "--account", alias, source, remote, code=125)
            invoke("pull", "--account", alias, remote, dest, code=125)
            assert not dest.exists()
        assert invoke("pull", "--account", alias, remote, dest) == expected
        assert dest.read_bytes() == payload

        # Exercise the exact 16 MiB limit once, keeping only a 64 KiB block in memory.
        if provider == "ssh":
            upload = root / "large upload 雪.bin"
            download = root / "large download 雪.bin"
            block = payload * 256
            digest = hashlib.sha256()
            with upload.open("xb") as stream:
                for _ in range(256):
                    stream.write(block)
                    digest.update(block)
            confirmation = (digest.hexdigest().encode() + b"\n", b"")
            assert invoke("push", "--account", alias, upload, remote, large=True) == confirmation
            assert invoke("pull", "--account", alias, remote, download, large=True) == confirmation
            with download.open("rb") as stream:
                for _ in range(256):
                    assert stream.read(len(block)) == block
                assert not stream.read(1)

            # The earlier, smaller download must survive a conflicting pull.
            out, err = invoke("pull", "--account", alias, remote, dest, large=True, code=125)
            assert not out and b"already exists" in err
            assert dest.read_bytes() == payload
