"""Collect manual receipts in isolated job histories without launching a provider."""
from base64 import b64encode
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


binary = Path(sys.argv[1]).resolve()
job_id = "0123456789abcdef"


def receipt(code, out, err):
    result = {"job": job_id, "exit": code, "stdout_dropped": 3, "stderr_dropped": 0}
    for name, data in (("stdout", out), ("stderr", err)):
        result[name] = b64encode(data).decode("ascii")
        result[name + "_sha256"] = sha256(data).hexdigest()
    return result


def check(provider, state, code, *, stdin, compact=False):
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
                       tail=4, message="Waiting for manual collection")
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
            data = (json.dumps(payload) + "\r\n").encode().ljust(size, b" ")
            if stdin:
                return cli("collect", "-", "--json", expected=expected, data=data)
            path = root / "manual receipt.json"
            path.write_bytes(data)
            return cli("collect", path, "--json", expected=expected)

        def reject(payload, *, size=0):
            collect(payload, 125, size=size)
            assert json.loads(cli("status", "--json").stdout) == initial
            for name in ("stdout", "stderr", "receipt.json"):
                assert not (job / name).exists(), name

        out, err = b"\x00ok\xff", b"E\x00\n"
        if compact:
            err += b"\xfb"
            valid = dict(job=job_id, exit=code, o=b64encode(out).decode("ascii"), od=3,
                         e=b64encode(err).decode("ascii"), ed=2**63 + 7)
            checksum_input = "\n".join(map(str, valid.values())).encode("ascii")
            valid["h"] = b64encode(sha256(checksum_input).digest()).decode("ascii")
            if provider not in ("codex-agent", "claude"):
                reject(valid)
                return
            # Both tails are full, so only the checksum rules out these counts.
            reject(dict(valid, od=4))
            reject(dict(valid, ed=valid["ed"] - 1))
        else:
            valid = receipt(code, out, err)
            reject(dict(valid, stderr_sha256="0" * 64))
            # The digest matches, but dropping a byte requires a full four-byte tail.
            reject(dict(valid, stderr_dropped=1))

        limit = 4 * 1024 * 1024
        if stdin:
            # Truncating this input at the limit would leave a valid receipt.
            reject(valid, size=limit + 1)

        accepted = json.loads(collect(valid, code, size=limit if stdin else 0).stdout)
        assert accepted["id"] == job_id and accepted["manual"] is True, accepted
        assert accepted["state"] == ("failed" if code else "done") and accepted["exit"] == code
        assert accepted["stdout_dropped"] == 3
        assert accepted["stderr_dropped"] == (valid["ed"] if compact else 0)
        assert "message" not in accepted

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
check("claude", "submitting", 0, stdin=False, compact=True)
check("claude", "unknown", 0, stdin=False, compact=True)
check("claude", "awaiting_receipt", 23, stdin=True, compact=True)
check("gemini", "unknown", 0, stdin=False, compact=True)
