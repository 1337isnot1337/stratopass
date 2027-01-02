"""An oversized command must stop locally before either provider is contacted."""
import fcntl
from hashlib import shake_256
import json
from pathlib import Path
import subprocess
import sys
import tempfile

binary = Path(sys.argv[1]).resolve()
# The bytes remain too large after lossless compression and Base64 encoding.
data = shake_256(b"script outside the terminal limit").hexdigest(128 * 1024).encode()
script = b"#" + data + b"\nraise SystemExit(9)\n"

for provider, workspace in (("gemini", "1638d27f-21fe-49b3-89ce-ec8fa85aed61"),
                            ("raft", "build:" + "ab" * 16)):
    limit = 120 if provider == "raft" else 128
    message = f"Encoded {'Raft ' if provider == 'raft' else ''}command must be under {limit} KiB. Split the input or use SSH."
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        env = dict(HOME=str(root), PATH=str(root), STRATO_STATE=str(root / "state"))
        for tool in ("agy", "tmux", "raft"):
            path = root / tool
            path.write_text('#!/bin/sh\n: >"$HOME/contacted"\nexit 7\n')
            path.chmod(0o700)

        def cli(*args, source=b"", code=0):
            result = subprocess.run([binary, *args, "--json"], cwd=root, env=env,
                                    input=source, capture_output=True, timeout=10)
            assert result.returncode == code, (result.returncode, args)
            return json.loads(result.stdout)

        def reject(*args, source=b""):
            p = subprocess.run([binary, *args], cwd=root, env=env, input=source,
                               capture_output=True, timeout=10)
            assert p.returncode == 125 and not p.stdout, args
            assert message.encode() in p.stderr, p.stderr
            if args[0] == "batch":
                assert b"batch entry 2" in p.stderr

        target = ["--provider", provider, "-w", workspace]
        reject("run", "--dry-run", *target, "--python", "-", source=script)
        reject("submit", "--dry-run", *target, "--stdin", "-", "--", "cat", source=data)
        (root / "input").write_bytes(data)
        files = [*target, "--file", "input", "--", "cat", "input"]
        reject("run", "--dry-run", "--json", *files)

        # Even a real batch must reject the entire manifest before starting row one.
        first = ["--provider", "local", "--", "/bin/sh", "-c", ": >started"]
        (root / "batch").write_text(json.dumps([first, files]))
        for options in (("--check",), ("--dry-run", "--json"), ("--jobs", "1")):
            reject("batch", "batch", *options)
        assert not (root / "started").exists() and not (root / "contacted").exists()
        assert not (root / "state").exists()

        # A large but compressible input still fits. File wrapping is part of the count.
        (root / "input").write_bytes(b"abc" * 100000)
        p = subprocess.run([binary, "run", "--dry-run", "--json", *files], cwd=root,
                           env=env, capture_output=True, check=True, timeout=10)
        plan = json.loads(p.stdout)
        assert plan["files"] == 1 and plan["argc"] == 2 and plan["state"] == "planned"
        assert 0 < plan["command_bytes"] < 128 * 1024
        assert cli("batch", "batch", "--dry-run")[1] == plan

        # Sharing an encoded script must not share other parts of the command.
        (root / "small").write_bytes(b"x" * len(data))
        short = [*target, "--python", "small", "--timeout", "2"]
        long = [*target, "--python", "small", "--timeout", "100", "--tail", "44000"]
        (root / "batch").write_text(json.dumps([short, long, short]))
        a, b, c = cli("batch", "batch", "--dry-run")
        assert a == c == cli("run", "--dry-run", *short)
        assert b == cli("run", "--dry-run", *long)
        assert a["command_bytes"] != b["command_bytes"]

        # Keep the same byte count but change the data between rows.
        (root / "input").write_bytes(data)
        for option in ("--file", "--stdin"):
            rows = [[*target, option, name, "--", "cat"] for name in ("small", "input")]
            (root / "batch").write_text(json.dumps(rows))
            reject("batch", "batch", "--check")
        rows = [[*target, "--python", name] for name in ("small", "input")]
        (root / "batch").write_text(json.dumps(rows))
        reject("batch", "batch", "--check")
        assert not (root / "contacted").exists() and not (root / "state").exists()

        job = cli("run", "--provider", provider, "-w", workspace, "--python", "-", source=script, code=125)
        assert not (root / "contacted").exists()
        assert job["state"] == "blocked" and job["exit"] is None
        assert job["provider"] == provider and job["command_bytes"] >= limit * 1024
        assert job["message"] == message
        assert cli("status", job["id"]) == job
        health = cli("health")
        assert health["reason_counts"]["command_too_large"] == 1
        assert health["recent_failures"][0]["reason"] == "command_too_large"
        assert health["hint"] == job["message"]

        # An unusable request must never wait behind another job or query live quota.
        registry = root / "accounts.json"
        registry.write_text(json.dumps({"accounts": {"vm": {"provider": provider, "workspace": workspace}},
                                        "quota_command": str(root / "agy")}))
        registry.chmod(0o600)
        env["STRATO_ACCOUNTS"] = str(registry)
        slots = root / ".slots"
        slots.mkdir(mode=0o700, exist_ok=True)
        with (slots / "vm.lock").open("wb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            control = cli("run", "--account", "vm", "--python", "-", source=b"pass", code=125)
            assert control["message"] == "account slot busy"
            busy = cli("run", "--account", "vm", "--wait-slot", "1", "--python", "-",
                       source=script, code=125)
        assert busy["state"] == "blocked" and busy["message"] == job["message"]
        assert busy["command_bytes"] == job["command_bytes"]
        assert busy["slot_wait_ms"] == 0 and "started_ms" not in busy
        waits = cli("health")["account_slot_wait_ms"]["vm"]
        assert waits["known"] == 1 and waits["unknown"] == 0
        assert not (root / "contacted").exists()
