"""Offline health reports from synthetic local history."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

binary = Path(sys.argv[1]).resolve()
with tempfile.TemporaryDirectory() as tmp:
    store = Path(tmp) / "state"
    env = dict(os.environ, HOME=tmp, STRATO_STATE=str(store))

    def health(*args, code=0):
        proc = subprocess.run([binary, "health", *args], cwd=tmp, env=env, timeout=10,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True)
        assert proc.returncode == code, proc
        assert "canary" not in proc.stdout + proc.stderr, proc
        if code == 0:
            assert not proc.stderr, proc
        return proc.stdout

    def check_brief(report, *args):
        text = health(*args)
        assert len(text.splitlines()) == 1, text
        # Allow only overall counters, regardless of order, separators or omitted zeros.
        fields = re.findall(r"\w+", text)
        if fields[:1] == ["overall"]:
            fields = fields[1:]
        assert len(fields) % 2 == 0, text
        expected = [(key, str(value)) for key, value in report["overall"].items()
                    if value or key == "jobs" or key in fields]
        assert sorted(zip(fields[::2], fields[1::2])) == sorted(expected), text

    for args in (("--since",), ("--since", "0"), ("--since", "-1"), ("--since", "3s"),
                 ("--since", "18446744073709551616"), ("--since", "1", "--since", "2"),
                 ("--provider",), ("--provider", ""), ("--provider", "CODEX"),
                 ("--provider", "canary"), ("--provider", "ssh", "--provider", "codex"),
                 ("--account",), ("--account", ""), ("--account", "--json"), ("--account", ".bad"),
                 ("--account", "a/b"), ("--account", "x" * 65), ("--account", "a", "--account", "b"),
                 ("--brief", "--brief"), ("--brief", "--json"), ("--json", "--brief"),
                 ("--json", "--json"), ("--since", "--json", "1"), ("extra",)):
        health(*args, code=125)

    empty = json.loads(health("--json"))
    assert set(empty) == {"since_seconds", "overall", "providers", "accounts", "reason_counts",
                          "recent_failures", "recent_failures_truncated", "hint"}, empty
    assert empty["reason_counts"] == {"provider_declined": 0, "remote_precondition_failed": 0}, empty
    assert empty["since_seconds"] == 86400 and empty["overall"]["jobs"] == 0, empty
    assert empty["providers"] == empty["accounts"] == {} and empty["recent_failures"] == [], empty
    check_brief(empty, "--brief")
    now = time.time_ns() // 1_000_000
    missing_state = object()

    def record(i, state, age, **fields):
        job = dict(id=f"{i:016x}", state=state, created_ms=now - age * 1000,
                   provider="ssh", account="build-1", workspace="canary", message="canary",
                   email="canary@example.org", argv=["canary"], stdout="canary", stderr="canary")
        if state is missing_state:
            del job["state"]
        job.update(fields)
        directory = store / "jobs" / f"{i:016x}"
        directory.mkdir(mode=0o777 if os.name == "nt" else 0o700)
        (directory / "meta.json").write_text(json.dumps(job), encoding="utf-8")
        return directory

    record(1, "done", 5, exit=0, stdout_dropped=7, stderr_dropped=1)
    record(2, "failed", 20, exit=7)
    record(3, "failed", 10, exit=124, stderr_dropped=3)
    record(4, "blocked", 15, exit=None)
    record(5, "unknown", 30, provider="codex", account="lab")
    record(6, "awaiting_receipt", 90, provider="claude", account=None,
           remote_id="canary", url="https://canary.invalid/")
    stopped = record(7, "cancelled", 110, exit=130, input_cleanup_pending=True)
    (stopped / "script").touch()
    record(8, "failed", 90000, exit=2)
    record(9, "failed", 0, created_ms=None)
    record(10, "failed", 0, created_ms=now + 86400000)
    record(11, "canary", 40, account="canary@example.org", provider="canary", exit="canary",
           stdout_dropped="canary", stderr_dropped=-1)

    # Filter by the recorded provider before inspecting pending inputs.
    cloud = json.loads(health("--provider", "codex", "--json"))
    assert cloud["overall"]["jobs"] == cloud["overall"]["unknown"] == 1
    assert cloud["providers"] == {"codex": cloud["overall"]}
    assert cloud["accounts"] == {"lab": cloud["overall"]}
    assert [e["id"] for e in cloud["recent_failures"]] == [f"{5:016x}"]
    assert json.loads(health("--account", "lab", "--provider", "codex", "--json")) == cloud
    assert json.loads(health("--provider", "codex-agent", "--json"))["overall"]["jobs"] == 0
    assert json.loads(health("--account", "lab", "--provider", "ssh", "--json"))["overall"]["jobs"] == 0
    assert json.loads(health("--provider", "claude", "--json"))["overall"]["awaiting_receipt"] == 1
    assert (stopped / "script").exists()

    report = json.loads(health("--json"))
    saved = json.loads((stopped / "meta.json").read_bytes())
    assert (saved["state"], saved["exit"]) == ("cancelled", 130)
    assert "input_cleanup_pending" not in saved and not (stopped / "script").exists()
    assert report["overall"] == dict(jobs=8, success=1, program_failed=1, possible_timeout=1,
                                     blocked=1, unknown=2, awaiting_receipt=1, cancelled=1,
                                     active=0, truncated=2), report
    assert set(report["accounts"]) == {"build-1", "lab"}, report
    assert report["providers"]["ssh"] == report["accounts"]["build-1"], report
    assert report["providers"]["unknown"]["unknown"] == report["accounts"]["lab"]["unknown"] == 1
    failures = report["recent_failures"]
    assert [row["id"] for row in failures] == [f"{i:016x}" for i in (3, 4, 2, 5, 11, 6)]
    assert failures[0]["exit"] == 124 and failures[0]["kind"] == "possible_timeout"
    assert "has_remote_id" not in failures[0]
    assert failures[3]["has_remote_id"] is False and failures[-1]["has_remote_id"] is True
    assert not report["recent_failures_truncated"]
    assert "stratopass collect" in report["hint"] and "before retrying" in report["hint"]
    text = health()
    assert "build-1" in text and "possible_timeout=1" in text and "before retrying" in text
    check_brief(report, "--brief")
    short = json.loads(health("--since", "60", "--json"))
    assert short["overall"]["jobs"] == 6 and "collect" not in short["hint"]
    check_brief(short, "--since", "60", "--brief")
    extended = json.loads(health("--json", "--since", "100000"))
    assert extended["overall"]["jobs"] == 9
    check_brief(extended, "--brief", "--since", "100000")

    if os.name == "posix":
        import fcntl
        with (record(12, "running", 2) / "worker.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            running = json.loads(health("--json"))
            assert running["overall"]["active"] == 1
            check_brief(running, "--brief")

    for i in range(20, 35):
        record(i, "failed", 100 - i, exit=1)
    limited = json.loads(health("--json"))
    assert limited["recent_failures_truncated"] and len(limited["recent_failures"]) == 10
    assert limited["overall"]["program_failed"] == 16
    assert all(row["id"] != f"{20:016x}" for row in limited["recent_failures"])
    times = [row["created_ms"] for row in limited["recent_failures"]]
    assert times == sorted(times, reverse=True)

    # A stored turn can be measured even when program execution is unknown.
    store = Path(tmp) / "usage"
    env["STRATO_STATE"] = str(store)
    health("--json")
    agent = dict(provider="codex-agent", mode="agent")
    full = dict(input_tokens=40, cached_input_tokens=9, cache_write_input_tokens=0,
                output_tokens=4, reasoning_output_tokens=2, total_tokens=44, extra="canary")
    record(1, "done", 1, exit=0, usage=full, **agent)
    record(2, "failed", 2, exit=124, usage=dict(input_tokens=10, output_tokens=1), **agent)
    record(3, "unknown", 3600, exit=None, usage=dict(input_tokens=5, cached_input_tokens=0), **agent)
    record(4, "done", 4, exit=0, **agent)
    record(5, "done", 5, exit=0, usage=dict(input_tokens=0, output_tokens=0, extra=99), **agent)
    record(6, "failed", 1, exit=256, usage=full, **agent)
    record(7, "unknown", 1, exit=1, usage=full, **agent)
    record(8, "blocked", 1, exit=None, usage=full, **agent)
    record(9, "done", 1, exit=0, provider="codex", mode="direct", usage=full)
    record(10, "done", 90000, exit=0, usage=full, **agent)
    record(11, "done", 1, exit=0, usage=full, account="canary/path", **agent)
    record(12, "done", 1, exit=0, usage=full, provider="codex-agent", mode="direct")
    record(13, "done", 1, exit=0, account="large", usage=dict(input_tokens=2**64 - 1), **agent)
    record(14, "done", 1, exit=0, account="large", usage=dict(input_tokens=1, output_tokens=7), **agent)
    for i, value in enumerate((True, -1, 1.5, "canary", 2**64, None, ["canary"], dict(canary=1)), 20):
        record(i, "done", 1, exit=0, account="bad", usage=dict(full, input_tokens=value), **agent)
    record(30, "done", 1, exit=0, account="bad", usage=dict(full, cached_input_tokens=41), **agent)
    record(31, "done", 1, exit=0, account="bad", usage=dict(full, reasoning_output_tokens=5), **agent)
    record(32, "done", 1, exit=0, account="bad", usage=["canary"], **agent)
    measured = json.loads(health("--json"))

    def counter(known, total):
        return dict(known=known, unknown=5 - known, total=total, mean=total / known)

    assert measured["account_codex_usage"] == {
        "build-1": dict(input_tokens=counter(3, 55), cached_input_tokens=counter(2, 9),
                        cache_write_input_tokens=counter(1, 0), output_tokens=counter(2, 5),
                        reasoning_output_tokens=counter(1, 2), total_tokens=counter(1, 44)),
        "large": dict(input_tokens=dict(known=2, unknown=0, total=None, mean=None, overflow=True),
                      output_tokens=dict(known=1, unknown=1, total=7, mean=7)),
    }
    short = json.loads(health("--since", "60", "--json"))["account_codex_usage"]["build-1"]
    assert short["input_tokens"] == dict(known=2, unknown=2, total=50, mean=25)
    assert all("usage" not in row for row in measured["recent_failures"])
    assert "input_tokens" not in health()
    check_brief(measured, "--brief")

    # Older unconfirmed jobs can omit a null exit. Their measurements and
    # missing readings still count outside the ten displayed failures.
    archived = dict(agent, account="archive")
    record(40, "unknown", 3600, usage=dict(input_tokens=37, output_tokens=66), **archived)
    record(41, "unknown", 3500, **archived)
    record(42, "unknown", 3400, exit=None, usage=dict(input_tokens=3), **archived)
    record(43, "unknown", 3300, exit=None, usage=dict(input_tokens=999, output_tokens=True), **archived)
    record(44, "unknown", 3200, exit=125, usage=full, **archived)
    for i in range(50, 114):
        record(i, "failed", i, exit=23, usage=dict(output_tokens=1), **archived)
    filtered = ("--account", "archive")
    window = json.loads(health(*filtered, "--json"))
    assert window["recent_failures_truncated"] and len(window["recent_failures"]) == 10
    assert window["reason_counts"]["invalid_metadata"] == 1
    assert window["account_codex_usage"] == {
        "archive": dict(input_tokens=dict(known=2, unknown=66, total=40, mean=20),
                        output_tokens=dict(known=65, unknown=3, total=130, mean=2)),
    }
    recent = json.loads(health(*filtered, "--since", "900", "--json"))
    assert recent["account_codex_usage"] == {
        "archive": dict(output_tokens=dict(known=64, unknown=0, total=64, mean=1)),
    }
    check_brief(window, *filtered, "--brief")

    # Keep malformed terminal records visible as unverified, without exposing raw metadata.
    store = Path(tmp) / "malformed"
    env["STRATO_STATE"] = str(store)
    health("--json")
    record(1, "failed", 1, provider=["canary"], account={"name": "canary"}, exit="canary",
           remote_id="canary", usage={"email": "canary"}, script="canary")
    record(2, "done", 2, account=".canary", exit=1)
    record(3, "failed", 3, account="canary" * 11, exit=0)
    record(4, "failed", 4, account="canary\n", exit=2**64 - 1)
    record(5, "failed", 5, account="canary/path", exit=124.1)
    record(6, "failed", 6, account="canary\x00hidden")
    broken = record(7, "failed", 7, account="canary", exit=7)
    (broken / "meta.json").write_text('{"message":"canary"', encoding="utf-8")
    record(8, "failed", 8, id="canary", exit=42)
    # Missing and null states both count as unknown. Neither authorizes collection.
    missing = record(11, missing_state, 11, provider="claude", account=None)
    record(12, None, 12, provider="claude", account=None)
    record(13, missing_state, 13, provider="claude", account=None, id="canary")
    damaged = json.loads(health("--json"))
    assert damaged["accounts"] == {} and damaged["overall"]["jobs"] == 8
    assert damaged["overall"]["unknown"] == 8 and damaged["overall"]["success"] == 0
    assert damaged["providers"]["claude"]["unknown"] == 2
    assert damaged["reason_counts"]["invalid_metadata"] == 8
    assert all(row["reason"] == "invalid_metadata" for row in damaged["recent_failures"])
    assert all(set(row) == {"id", "created_ms", "provider", "kind", "exit", "has_remote_id", "reason"}
               for row in damaged["recent_failures"])
    assert [row["exit"] for row in damaged["recent_failures"]] == [None, 1, 0] + [None] * 5
    assert [(row["id"], row["kind"]) for row in damaged["recent_failures"][-2:]] == [
        (f"{i:016x}", "unknown") for i in (11, 12)]
    assert "collect" not in health()
    assert "state" not in json.loads((missing / "meta.json").read_text(encoding="utf-8"))

    # A program can also exit with a status normally used for a launch failure.
    record(9, "failed", 9, exit=126)
    record(10, "failed", 10, exit=127)
    launch = json.loads(health("--json"))
    assert launch["overall"]["program_failed"] == 2 and launch["overall"]["blocked"] == 0
    assert "126" in launch["hint"] and "127" in launch["hint"]

    for i in range(20, 52):
        record(i, "done", i, account=f"worker-{i}", exit=0)
    workers = [line for line in health().splitlines() if line.startswith("account=worker-")]
    assert len(workers) == 32 and all("=0" not in line and "success=1" in line for line in workers)
    many = json.loads(health("--json"))
    assert many["accounts"]["worker-20"]["blocked"] == 0
    check_brief(many, "--brief")

    # Match result's status range. Invalid exits stay visible as unverified jobs.
    store = Path(tmp) / "exit-range"
    env["STRATO_STATE"] = str(store)
    health("--json")
    record(1, "failed", 1, exit=-1)
    record(2, "failed", 1, exit=256)
    # Distinct jobs can share a timestamp and remote session. Ignore a copied metadata file.
    record(3, "failed", 1, exit=255, remote_id="canary")
    record(4, "failed", 1, exit=255, remote_id="canary")
    record(5, "failed", 1, exit=255, remote_id="canary", id=f"{3:016x}")
    record(6, "failed", 1, provider="local", exit=-1, account=None)
    record(7, "failed", 1, provider="local", exit=256, account=None)
    bounds = json.loads(health("--json"))
    ssh = bounds["providers"]["ssh"]
    assert ssh == bounds["accounts"]["build-1"]
    assert ssh["jobs"] == 4 and ssh["program_failed"] == ssh["unknown"] == 2
    wide = os.name == "nt"
    assert bounds["overall"]["jobs"] == 6 and bounds["overall"]["program_failed"] == (4 if wide else 2)
    assert bounds["overall"]["unknown"] == (2 if wide else 4)
    assert bounds["reason_counts"]["invalid_metadata"] == bounds["overall"]["unknown"]
    rows = bounds["recent_failures"]
    assert [row["id"] for row in rows] == [f"{i:016x}" for i in (7, 6, 4, 3, 2, 1)]
    assert [row["exit"] for row in rows] == ([256, -1] if wide else [None, None]) + [255, 255, None, None]
    check_brief(bounds, "--brief")

    # A remote ID can help with reconciliation. Its presence alone never authorizes collection.
    store = Path(tmp) / "recovery"
    env["STRATO_STATE"] = str(store)
    health("--json")
    record(1, "unknown", 1, remote_id="canary", url="https://canary.invalid/")
    record(2, "unknown", 2, provider="codex", remote_id="")
    record(3, "unknown", 3, provider="local", remote_id={"id": "canary"})
    record(4, "blocked", 4, provider="claude")
    ssh = json.loads(health("--json"))
    assert "collect" not in ssh["hint"] and "before retrying" in ssh["hint"]
    unknown = [row for row in ssh["recent_failures"] if row["kind"] == "unknown"]
    assert [row["has_remote_id"] for row in unknown] == [True, False, False]
    text = health()
    assert "collect" not in text and "has_remote_id=true" in text and "has_remote_id=false" in text
    codex_advice = "Honor Codex refusals"
    gemini_advice = "original Gemini session"
    # Both providers can accept receipts without either specific failure being known.
    record(13, "unknown", 1, provider="gemini")
    record(5, "unknown", 5, provider="codex-agent", remote_id="canary")
    mixed = json.loads(health("--json"))
    assert all(word in mixed["hint"] for word in ("codex-agent", "gemini", "stratopass collect"))
    assert "ssh" not in mixed["hint"] and "claude" not in mixed["hint"]
    assert codex_advice not in mixed["hint"] and gemini_advice not in mixed["hint"]
    assert mixed["recent_failures"][-1]["has_remote_id"] is True

    # Only the fixed Codex decline message is safe to classify. Never echo provider prose.
    declined = "Codex reported it declined execution; verify the original session"
    record(6, "unknown", 6, provider="codex-agent", message=declined)
    record(7, "unknown", 7, provider="codex-agent", message=declined + " canary")
    record(8, "unknown", 8, provider="codex", message=declined)
    record(9, "blocked", 9, provider="codex-agent", message=declined)
    record(10, "failed", 10, provider="codex-agent", message=declined, exit=None)
    raw = health("--json")
    recovery = json.loads(raw)
    assert recovery["reason_counts"] == dict(empty["reason_counts"], provider_declined=1, invalid_metadata=1)
    assert codex_advice in recovery["hint"] and gemini_advice not in recovery["hint"]
    reasons = [row for row in recovery["recent_failures"] if "reason" in row]
    assert len(reasons) == 1 and reasons[0]["id"] == f"{6:016x}"
    assert reasons[0]["kind"] == "unknown" and reasons[0]["reason"] == "provider_declined"
    text = health()
    assert text.count("reason=provider_declined") == 1 and declined not in raw + text

    # A dead Claude worker leaves its lock file, staged script and private Git workspace.
    job = record(11, "running", 11, provider="claude", script=True, remote_id="session-test")
    (job / "worker.lock").touch()  # No process holds the lock.
    (job / "claude.owner").write_text(job.name, encoding="ascii")
    script = job / "script"
    script.write_bytes(b"echo canary\n")
    work = job / "claude-work"
    work.mkdir(mode=0o777 if os.name == "nt" else 0o700)
    (work / ".git").mkdir()
    (work / ".git" / "index").write_bytes(b"canary")
    (work / "stratopass_job.py").write_bytes(b"canary")
    outside = Path(tmp) / "outside"
    outside.mkdir()
    (outside / "keep").write_bytes(b"untouched")
    link = work / "link"
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(outside), str(link))
    else:
        link.symlink_to(outside, target_is_directory=True)
    assert (link / "keep").read_bytes() == b"untouched"

    proc = subprocess.run([binary, "status", job.name, "--json"], cwd=tmp, env=env, timeout=10,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True)
    assert proc.returncode == 0, proc
    status = json.loads(proc.stdout)
    assert status["state"] == "unknown" and status["exit"] is None, status
    assert status["remote_id"] == "session-test"
    assert json.loads((job / "meta.json").read_text(encoding="utf-8")) == status
    assert not os.path.lexists(work) and not os.path.lexists(script)
    assert (outside / "keep").read_bytes() == b"untouched"
    assert not (job / "claude.owner").exists()

    unowned = record(12, "running", 12, provider="claude")
    (unowned / "worker.lock").touch()
    (unowned / "claude-work").mkdir()
    subprocess.run([binary, "status", unowned.name], cwd=tmp, env=env,
                   check=True, capture_output=True, timeout=10)
    assert (unowned / "claude-work").is_dir()

    # Count exact reasons across the reporting window, beyond the ten most recent failures.
    store = Path(tmp) / "reasons"
    env["STRATO_STATE"] = str(store)
    health("--json")
    precondition = ("Gemini remote terminal failed a precondition. Check the original session "
                    "and workspace before retrying")
    diagnostic = "sending command to remote terminal: failed_precondition: canary"
    record(2, "failed", 2, provider="codex-agent", exit=125)
    record(3, "unknown", 3, provider="gemini", message=precondition, exit=None,
           remote_id="canary-session", app="canary-app", diagnostic=diagnostic)
    record(4, "unknown", 4, provider="gemini", message=precondition + " canary")
    record(5, "unknown", 5, provider="ssh", message=precondition)
    record(6, "blocked", 6, provider="gemini", message=precondition)
    record(7, "failed", 7, provider="gemini", message=precondition, exit=None)
    record(8, "unknown", 8, provider="gemini", message=diagnostic)
    record(9, "unknown", 9, provider="gemini", message=precondition[:-1])
    record(10, "failed", 10, exit=1)
    # Neither a program exit of 125 nor an old refusal warrants Codex advice.
    record(12, "unknown", 90000, provider="codex-agent", message=declined)
    hint = json.loads(health("--json"))["hint"]
    assert gemini_advice in hint and codex_advice not in hint

    record(1, "unknown", 1, provider="codex-agent", message=declined, exit=None)
    record(11, "unknown", 3600, provider="codex-agent", message=declined)
    record(13, "unknown", 3601, provider="gemini", message=precondition)
    record(14, "unknown", 3602, provider="gemini", message=precondition + " canary")
    record(15, "unknown", 90000, provider="gemini", message=precondition)
    raw, text = health("--json"), health()
    assert all(detail not in raw + text for detail in (declined, "Gemini remote terminal", "failed_precondition"))
    history = json.loads(raw)
    assert codex_advice in history["hint"] and gemini_advice in history["hint"]
    assert history["reason_counts"] == {
        "provider_declined": 2, "remote_precondition_failed": 2, "invalid_metadata": 1}, history
    check_brief(history, "--brief")
    agent = history["providers"]["codex-agent"]
    assert agent["jobs"] == 3 and agent["unknown"] == 2 and agent["program_failed"] == 1
    assert history["recent_failures_truncated"]
    recent = history["recent_failures"]
    assert [row["id"] for row in recent] == [f"{i:016x}" for i in range(1, 11)]
    assert recent[0]["kind"] == "unknown" and recent[0]["exit"] is None
    assert recent[1]["kind"] == "program_failed" and recent[1]["exit"] == 125
    assert recent[2]["kind"] == "unknown" and recent[2]["has_remote_id"] is True
    assert [row.get("reason") for row in recent] == [
        "provider_declined", None, "remote_precondition_failed", None, None, None,
        "invalid_metadata", None, None, None]
    matches = [line for line in text.splitlines() if "reason=remote_precondition_failed" in line.split()]
    assert len(matches) == 1 and matches[0].startswith(f"{3:016x} gemini "), text

    # Only exact provider diagnostics from explicitly unknown jobs identify a missing receipt.
    store = Path(tmp) / "receipts"
    env["STRATO_STATE"] = str(store)
    health("--json")
    codex = "No unique verified Codex receipt"
    retry = ". Check the remote session before retrying"
    record(1, "failed", 1, provider="codex-agent", message=codex, exit=125)
    record(2, "unknown", 2, provider="codex-agent", message=codex + " canary")
    record(11, "unknown", 11, provider="codex", message=codex)
    record(12, "failed", 12, provider="codex-agent", message=codex, exit=None)
    record(13, "unknown", 13, provider="gemini", message="Gemini submission unconfirmed" + retry)
    other = json.loads(health("--json"))
    assert "receipt_unconfirmed" not in other["reason_counts"] and "single final JSON" not in other["hint"]
    assert [row.get("reason") for row in other["recent_failures"]] == [
        None, None, None, "invalid_metadata", "submission_unconfirmed"]
    assert other["reason_counts"]["submission_unconfirmed"] == 1

    messages = [
        ("codex-agent", codex),
        ("gemini", "Gemini disconnected without a verified receipt" + retry),
        ("gemini", "Could not capture Gemini terminal output" + retry),
        ("gemini", "Could not verify or save Gemini receipt" + retry),
        ("colab", "Colab interrupted without a receipt. Check colab sessions"),
        ("colab", "No Colab receipt. Check colab sessions before retrying"),
        ("colab-ssh", "No verified Colab SSH result. Inspect the session before retrying"),
        ("raft", "No verified Raft receipt. Check the box before retrying"),
    ]
    for i, (provider, message) in enumerate(messages, 3):
        record(i, "unknown", i, provider=provider, message=message, remote_id="canary-session")
    record(14, "unknown", 3600, provider="codex-agent", message=codex)  # Outside the ten shown.
    raw, text = health("--json"), health()
    receipts = json.loads(raw)
    assert receipts["reason_counts"] == dict(
        empty["reason_counts"], receipt_unconfirmed=len(messages) + 1, invalid_metadata=1,
        submission_unconfirmed=1)
    assert receipts["recent_failures_truncated"] and receipts["overall"]["program_failed"] == 1
    assert "single final JSON receipt" in receipts["hint"]
    assert all(message not in raw + text for _, message in messages)
    assert text.count("reason=receipt_unconfirmed") == len(messages)
    recent = receipts["recent_failures"]
    assert recent[0]["kind"] == "program_failed" and recent[0]["exit"] == 125
    assert [row.get("reason") for row in recent] == [None, None] + ["receipt_unconfirmed"] * len(messages)
    assert all(row["kind"] == "unknown" and row["exit"] is None for row in recent[1:])
    check_brief(receipts, "--brief")

    # Classify only fixed local observations, never provider prose, CLI-like exit codes or stale states.
    store = Path(tmp) / "delivery"
    env["STRATO_STATE"] = str(store)
    health("--json")
    invalid_event = "Codex CLI returned an invalid event"
    launch = "Could not start the Codex CLI"
    record(1, "unknown", 1, provider="codex-agent", message=invalid_event + " canary")
    record(2, "unknown", 2, provider="codex", message=invalid_event)
    record(3, "failed", 3, provider="codex-agent", message=launch, exit=127)
    record(4, "unknown", 4, provider="codex-agent", message=launch)
    record(5, "unknown", 5, provider="codex-agent", message=invalid_event, exit=125)
    record(6, "unknown", 6, provider="codex-agent", message="Codex CLI wait was cancelled")
    record(7, "unknown", 7, provider="codex-agent", message="Codex CLI wait timed out")
    delivery = json.loads(health("--json"))
    assert delivery["reason_counts"] == dict(empty["reason_counts"], invalid_metadata=1, cli_interrupted=2)
    assert [f.get("reason") for f in delivery["recent_failures"]] == [
        None, None, None, None, "invalid_metadata", "cli_interrupted", "cli_interrupted"]
    assert health().count("reason=cli_interrupted") == 2
    check_brief(delivery, "--brief")

    # Older clients did not record whether the transport, final answer or
    # local save failed. Keep exact diagnostics distinct from known causes.
    env["STRATO_STATE"] = str(Path(tmp) / "legacy")
    store = Path(env["STRATO_STATE"])
    health("--json")
    gemini_old = "Gemini submission unconfirmed" + retry
    codex_old = "Codex completion could not be confirmed"
    record(1, "unknown", 1, provider="gemini", message=gemini_old)
    record(2, "unknown", 2, provider="codex-agent", message=codex_old)
    record(3, "unknown", 3, provider="gemini", message=codex_old)
    record(4, "unknown", 4, provider="codex-agent", message=codex_old + " canary")
    record(5, "failed", 5, provider="gemini", message=gemini_old, exit=125)
    old = json.loads(health("--json"))
    assert old["reason_counts"] == dict(empty["reason_counts"], submission_unconfirmed=1,
                                        completion_unconfirmed=1)
    assert [row.get("reason") for row in old["recent_failures"]] == [
        "submission_unconfirmed", "completion_unconfirmed", None, None, None]
    assert old["overall"]["unknown"] == 4 and old["overall"]["program_failed"] == 1
    assert "canary" not in health() and "single final JSON" not in old["hint"]
    check_brief(old, "--brief")

    # Contradictory exits never trigger recovery advice, even with exact diagnostics.
    store = Path(tmp) / "inconsistent"
    env["STRATO_STATE"] = str(store)
    health("--json")
    record(1, "unknown", 1, provider="codex-agent", exit=125, message=declined)
    record(2, "unknown", 2, provider="gemini", exit=False, message=precondition)
    record(3, "unknown", 3, provider="codex-agent", exit="canary", message=codex)
    record(4, "awaiting_receipt", 4, provider="claude", exit=0, remote_id="canary")
    record(5, "cancelled", 5, exit=0)
    record(6, "cancelled", 6)
    record(7, "cancelled", 7, exit=None)
    record(8, "failed", 8, exit=130)
    active = record(9, "running", 9, exit=1)
    before = (active / "meta.json").read_bytes()
    invalid = json.loads(health("--json"))
    assert invalid["overall"] == dict(empty["overall"], jobs=9, unknown=6, cancelled=2, program_failed=1)
    assert invalid["reason_counts"] == dict(empty["reason_counts"], invalid_metadata=6)
    assert [row.get("reason") for row in invalid["recent_failures"]] == ["invalid_metadata"] * 5 + [
        None, "invalid_metadata"]
    assert not any(word in invalid["hint"] for word in (
        "collect", codex_advice, gemini_advice, "single final JSON"))
    check_brief(invalid, "--brief")
    assert (active / "meta.json").read_bytes() == before and not (active / "worker.lock").exists()

    # Count only confirmed account contention. The older generic error also covered quota failures.
    store = Path(tmp) / "slots"
    env["STRATO_STATE"] = str(store)
    health("--json")
    busy = "account slot busy"
    record(1, "blocked", 1, message=busy + " canary")
    record(2, "blocked", 2, account="other",
           message="account unavailable, changed or busy; check stratopass accounts --brief")
    record(3, "unknown", 3, message=busy)
    record(4, "blocked", 4, message=busy, account="canary@example.org")
    record(5, "blocked", 5, message=busy, provider="local")
    record(6, "blocked", 6, message=busy, exit=125)
    record(7, "blocked", 7, message=busy, account=None)
    record(8, "blocked", 8, message=busy, provider="canary")
    record(9, "blocked", 9, message=[busy])
    record(10, "blocked", 90000, message=busy, exit=None)
    other = json.loads(health("--json"))
    assert set(other) == set(empty)
    assert other["reason_counts"] == dict(empty["reason_counts"], invalid_metadata=1)
    assert "slot_busy" not in health()

    record(11, "blocked", 0, message=busy, exit=None)
    record(12, "blocked", 3600, message=busy, exit=None)
    record(13, "blocked", 3601, message=busy, exit=None, provider="codex", account="lab")
    raw, text = health("--json"), health()
    slots = json.loads(raw)
    assert slots["reason_counts"] == dict(empty["reason_counts"], account_slot_busy=3, invalid_metadata=1)
    assert slots["account_slot_busy_counts"] == {"build-1": 2, "lab": 1}
    assert slots["overall"]["blocked"] == 10 and slots["overall"]["unknown"] == 2
    assert slots["recent_failures_truncated"]
    for summary in (slots["overall"], *slots["accounts"].values(), *slots["providers"].values()):
        assert set(summary) == set(empty["overall"]), summary
    recent = slots["recent_failures"]
    assert [row.get("reason") for row in recent] == [
        "account_slot_busy", None, None, None, None, None, "invalid_metadata", None, None, None]
    assert recent[0]["kind"] == "blocked" and busy not in raw + text
    assert text.count("reason=account_slot_busy") == 1
    assert "slot_busy=0" not in text
    for name, count in slots["account_slot_busy_counts"].items():
        assert any(line.startswith(f"account={name} ") and f"slot_busy={count}" in line.split()
                   for line in text.splitlines()), text
    check_brief(slots, "--brief")
    short = json.loads(health("--json", "--since", "600"))
    assert short["account_slot_busy_counts"] == {"build-1": 1}
    assert short["reason_counts"]["account_slot_busy"] == 1

    # The only lab failure is outside the global top ten. Filtering must precede
    # recovery, aggregation and truncation, without consulting today's registry.
    registry = Path(tmp) / "accounts.json"
    registry.write_text("invalid", encoding="utf-8")
    env["STRATO_ACCOUNTS"] = str(registry)
    record(14, "unknown", 1, provider="codex-agent", account="Lab", message=declined)
    foreign = record(15, "running", 1, account="canary")
    (foreign / "script").write_bytes(b"canary")
    scoped = json.loads(health("--json", "--account", "lab"))
    assert scoped["overall"] == slots["accounts"]["lab"]
    assert scoped["providers"] == {"codex": scoped["overall"]}
    assert scoped["accounts"] == {"lab": scoped["overall"]}
    assert scoped["account_slot_busy_counts"] == {"lab": 1}
    assert scoped["reason_counts"] == dict(empty["reason_counts"], account_slot_busy=1)
    assert not scoped["hint"] and not scoped["recent_failures_truncated"]
    assert [row["id"] for row in scoped["recent_failures"]] == [f"{13:016x}"]
    text = health("--account", "lab")
    assert "account=lab" in text and "build-1" not in text and "codex-agent" not in text
    check_brief(scoped, "--brief", "--account", "lab")
    assert json.loads(health("--account", "LAB", "--json")) == empty
    assert json.loads(health("--since", "600", "--account", "lab", "--json")) == dict(
        empty, since_seconds=600)
    assert (foreign / "script").read_bytes() == b"canary" and not (foreign / "worker.lock").exists()

    # A time window must exclude jobs before recovering an abandoned worker
    # or cleaning its input. File dates are not the recorded start time.
    store = Path(tmp) / "time-window"
    env["STRATO_STATE"] = str(store)
    health("--json")
    now = time.time_ns() // 1_000_000
    old = record(1, "running", 7200, exit=None)
    pending = record(2, "done", 7200, exit=0, input_cleanup_pending=True)
    future = record(3, "running", -7200)
    invalid = record(4, "running", 0, created_ms=None)
    fresh = record(5, "done", 2, exit=0)
    os.utime(fresh / "meta.json", (1600000000, 1600000000))
    excluded = [old, pending, future, invalid]
    for job in excluded:
        (job / "script").write_bytes(b"canary")

    def snapshots(jobs):
        return {p: p.read_bytes() for job in jobs for p in job.iterdir()}

    before = snapshots(excluded)
    narrow = json.loads(health("--since", "60", "--account", "build-1", "--json"))
    assert narrow["overall"]["jobs"] == narrow["overall"]["success"] == 1
    check_brief(narrow, "--since", "60", "--brief")
    assert snapshots(excluded) == before

    broad = json.loads(health("--json"))
    assert broad["overall"]["jobs"] == 3 and broad["overall"]["unknown"] == 1
    assert not (old / "script").exists() and not (pending / "script").exists()
    assert snapshots([future, invalid]) == {p: data for p, data in before.items()
                                             if p.parent in (future, invalid)}

    # A wait budget alone tells us nothing about the time spent waiting.
    store = Path(tmp) / "slot-times"
    env["STRATO_STATE"] = str(store)
    health("--json")
    record(1, "done", 1, exit=0, wait_slot=60, slot_wait_ms=0)
    record(2, "blocked", 2, message=busy, wait_slot=1, slot_wait_ms=1004)
    record(3, "failed", 3, exit=23, wait_slot=30, slot_wait_ms=622)
    record(4, "done", 4, exit=0, wait_slot=60)
    record(5, "done", 5, exit=0, wait_slot=60, slot_wait_ms="canary")
    record(6, "done", 6, exit=0, wait_slot=60, slot_wait_ms=-1)
    record(7, "done", 7, exit=0, wait_slot=0, slot_wait_ms=400)
    record(8, "done", 8, exit=0, wait_slot=True, slot_wait_ms=400)
    record(9, "done", 9, exit=1, wait_slot=60, slot_wait_ms=500)
    record(10, "done", 10, exit=0, provider="local", wait_slot=60, slot_wait_ms=500)
    record(11, "done", 3600, exit=0, account="lab", wait_slot=60, slot_wait_ms=200)
    slots = json.loads(health("--json", "--since", "600"))
    assert slots["account_slot_wait_ms"] == {
        "build-1": {"known": 3, "unknown": 3, "total": 1626, "mean": 542}}, slots
    check_brief(slots, "--since", "600", "--brief")
    assert "slot_wait_ms=1626+?" in health("--account", "build-1")
    lab = json.loads(health("--json", "--account", "lab"))
    assert lab["account_slot_wait_ms"] == {
        "lab": {"known": 1, "unknown": 0, "total": 200, "mean": 200}}, lab

    # Count only automatic collection as a verified recovery. A nonzero
    # program exit can be a verified result, including exit 124.
    assert "gemini_recovery" not in slots
    record(12, "failed", 10, provider="gemini", terminal_frame_recovered=True, exit=23)
    record(13, "done", 11, provider="gemini", terminal_reopened=True, exit=0)
    record(14, "failed", 12, provider="gemini", terminal_reopened=True, exit=124,
           terminal_loss="client_exit", terminal_signal=9)
    record(15, "unknown", 13, provider="gemini", terminal_reopened=True,
           terminal_loss="client_exit", terminal_signal=9)
    record(16, "done", 14, provider="gemini", terminal_reopened=True, manual=True, exit=0,
           terminal_loss="server_missing", terminal_signal=9)
    record(17, "done", 15, provider="gemini", terminal_reopened=True, exit=17)
    record(18, "done", 16, provider="gemini", terminal_reopened="canary", exit=0)
    record(19, "done", 17, provider="ssh", terminal_frame_recovered=True, exit=0)
    record(20, "done", 18, provider="gemini", terminal_frame_recovered=True,
           terminal_reopened=True, exit=0)
    record(21, "done", 95, provider="gemini", terminal_frame_recovered=True, account="lab", exit=0)
    record(22, "failed", 21, provider="gemini", terminal_resized=True, exit=23)
    record(23, "unknown", 22, provider="gemini", terminal_resized=True)
    record(24, "done", 23, provider="gemini", terminal_resized=True, manual=True, exit=0)
    record(25, "done", 24, provider="gemini", terminal_resized="canary", exit=0)
    record(26, "done", 25, provider="gemini", terminal_resized=True, terminal_reopened=True, exit=0)
    recent = json.loads(health("--json", "--since", "60"))
    assert recent["gemini_recovery"] == {
        "last_screen_verified": 1, "reopened": 4, "verified_after_reopen": 2,
        "resized": 3, "verified_after_resize": 1, "client_signals": {"9": 2}}, recent
    check_brief(recent, "--since", "60", "--brief")
    lab = json.loads(health("--json", "--account", "lab"))
    assert lab["gemini_recovery"] == {
        "last_screen_verified": 1, "reopened": 0, "verified_after_reopen": 0,
        "resized": 0, "verified_after_resize": 0}, lab

    # Only live queued jobs contribute. The age is measured from creation
    # and queries must respect account filters and the history window.
    if os.name == "posix":
        from contextlib import ExitStack
        with ExitStack() as stack:
            for i, account, state, age in [(27, "build-1", "queued", 80), (28, "build-1", "queued", 21),
                                           (29, "lab", "queued", 40), (30, "lab", "running", 50)]:
                path = record(i, state, age, account=account, wait_slot=300,
                              **({"started_ms": now - 12000} if state == "running" else {}))
                lock = stack.enter_context((path / "worker.lock").open("w"))
                fcntl.flock(lock, fcntl.LOCK_EX)
            begin = int(time.time() * 1000)
            backlog = json.loads(health("--json"))
            end = int(time.time() * 1000)
            queue = backlog["account_queue"]
            assert set(backlog["account_in_flight"]) == {"lab"}, backlog
            occupied = backlog["account_in_flight"]["lab"]
            assert occupied["jobs"] == 1
            assert begin - now + 12000 <= occupied["oldest_ms"] <= end - now + 12000, occupied
            assert "in_flight=1 oldest_in_flight_ms=" in health("--account", "lab")
            assert set(queue) == {"build-1", "lab"} and backlog["overall"]["active"] == 4, backlog
            for name, count, age in (("build-1", 2, 80000), ("lab", 1, 40000)):
                assert queue[name]["jobs"] == count, backlog
                assert begin - now + age <= queue[name]["oldest_ms"] <= end - now + age, queue
            filtered = json.loads(health("--account", "build-1", "--since", "60", "--json"))
            assert set(filtered["account_queue"]) == {"build-1"}, filtered
            assert "account_in_flight" not in filtered
            assert filtered["account_queue"]["build-1"]["jobs"] == 1, filtered
            assert "queued=2 oldest_queued_ms=" in health("--account", "build-1")
            check_brief(backlog, "--brief")
            # Preflight, a missing clock, or a time outside the job's
            # lifetime cannot tell us when the oldest job started.
            for i, start in enumerate((None, now + 1000000, now - 60000, "canary", False), 41):
                alias = "clock-" + str(i)
                fields = {} if start is None else {"started_ms": start}
                path = record(i, "submitting", 20, account=alias, **fields)
                lock = stack.enter_context((path / "worker.lock").open("w"))
                fcntl.flock(lock, fcntl.LOCK_EX)
            clocks = json.loads(health("--json"))["account_in_flight"]
            assert all(clocks["clock-" + str(i)] == {"jobs": 1} for i in range(41, 46))
            assert "oldest_in_flight_ms" not in health("--account", "clock-41")
        settled = json.loads(health("--json"))
        assert "account_queue" not in settled and "account_in_flight" not in settled

    # A local signal can explain an unconfirmed job even if a new client
    # could not start. It never substitutes for the program's exit code.
    def lost(i, signal, **fields):
        metadata = dict(provider="gemini", terminal_loss="client_exit", terminal_signal=signal,
                        account="signals", exit=None)
        metadata.update(fields)
        record(i, "unknown", 2, **metadata)

    lost(31, 9)
    lost(32, 15, terminal_reopened=True)
    for i, value in enumerate((0, -1, 128, 9.5, "9canary", True), 33):
        lost(i, value)
    lost(39, 9, provider="ssh")
    lost(40, 9, terminal_loss="server_missing")
    opts = ["--account", "signals"]
    signals = json.loads(health(*opts, "--json"))
    assert signals["gemini_recovery"]["client_signals"] == {"9": 1, "15": 1}
    assert signals["gemini_recovery"]["reopened"] == 1
    rows = signals["recent_failures"]
    assert len(rows) == 10 and all(row["exit"] is None for row in rows)
    assert {int(row["id"], 16): row["terminal_signal"] for row in rows
            if "terminal_signal" in row} == {31: 9, 32: 15}
    plain = health(*opts)
    assert plain.count("local_client_signal=") == 2 and "local_client_signal=9" in plain
    check_brief(signals, *opts, "--brief")

    # Existing histories keep the diagnostics written by older releases.
    gemini_message = "Gemini command too large. Use a smaller script"
    raft_message = "Encoded Raft command must be under 128 KiB"
    size_message = "Encoded command must be under 128 KiB. Split the input or use SSH."
    for i, (provider, state, message) in enumerate((
        ("gemini", "blocked", gemini_message),
        ("raft", "blocked", raft_message),
        ("gemini", "blocked", size_message),
        ("raft", "blocked", size_message),
        ("gemini", "blocked", raft_message),
        ("raft", "blocked", gemini_message),
        ("ssh", "blocked", size_message),
        ("gemini", "unknown", size_message),
        ("raft", "blocked", size_message + " canary"),
        ("gemini", "blocked", ["canary"]),
    ), 61):
        record(i, state, 3, provider=provider, account="sizes", message=message, exit=None)
    sizes = json.loads(health("--account", "sizes", "--json"))
    assert sizes["reason_counts"]["command_too_large"] == 4
    matched = {int(row["id"], 16) for row in sizes["recent_failures"]
               if row.get("reason") == "command_too_large"}
    assert matched == {61, 62, 63, 64}
    assert sizes["hint"].count(size_message) == 1 and "canary" not in json.dumps(sizes)
    check_brief(sizes, "--account", "sizes", "--brief")

    dock_message = "Encoded Dock command too large (112 KiB limit). Stage files separately"
    for i, (provider, state, message) in enumerate((
        ("dock", "blocked", dock_message), ("dock", "unknown", dock_message),
        ("gemini", "blocked", dock_message), ("dock", "blocked", size_message),
    ), 80):
        record(i, state, 3, provider=provider, account="portals", message=message, exit=None)
    portals = json.loads(health("--account", "portals", "--json"))
    assert portals["reason_counts"]["command_too_large"] == 1
    assert "112 KiB" in portals["hint"] and "128 KiB" not in portals["hint"]
    both = json.loads(health("--json"))
    assert both["hint"].count("112 KiB") == both["hint"].count("128 KiB") == 1
