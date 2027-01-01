"""An oversized command must stop locally before either provider is contacted."""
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

        job = cli("run", "--provider", provider, "-w", workspace, "--python", "-", source=script, code=125)
        assert not (root / "contacted").exists()
        assert job["state"] == "blocked" and job["exit"] is None
        assert job["provider"] == provider and job["command_bytes"] >= 128 * 1024
        assert job["message"] == "Encoded command must be under 128 KiB. Split the input or use SSH."
        assert cli("status", job["id"]) == job
        health = cli("health")
        assert health["reason_counts"]["command_too_large"] == 1
        assert health["recent_failures"][0]["reason"] == "command_too_large"
        assert health["hint"] == job["message"]
