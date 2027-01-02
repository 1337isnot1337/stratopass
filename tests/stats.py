"""Exercise stats with an isolated job history and no remote providers."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

binary = Path(sys.argv[1]).resolve()

with tempfile.TemporaryDirectory() as tmp:
    store = Path(tmp) / "state"
    env = dict(os.environ, HOME=tmp, STRATO_STATE=str(store))

    def cli(*args, expected=0):
        result = subprocess.run([binary, *args], cwd=tmp, env=env, timeout=15,
                                stdin=subprocess.DEVNULL, text=True, capture_output=True)
        assert result.returncode == expected, result
        return result.stdout

    empty = json.loads(cli("stats", "--json"))
    assert empty["overall"]["jobs"] == 0 and empty["providers"] == {}, empty
    assert empty["overall"]["wall_ms"]["mean"] is None, empty

    assert json.loads(cli("stats", "--by-account", "--json")) == {"overall": empty["overall"], "accounts": {}}

    cli("run", "--provider", "local", "--", sys.executable, "-I", "-c", "pass")
    cli("run", "--provider", "local", "--", sys.executable, "-I", "-c", "raise SystemExit(1)", expected=1)
    report = json.loads(cli("stats", "--json"))
    overall = report["overall"]
    assert report["providers"] == {"local": overall}, report
    assert overall["jobs"] == 2 and overall["states"] == {"done": 1, "failed": 1}, overall
    assert overall["unknown_exit"] == 0, overall
    for key in ("success_wall_ms", "error_wall_ms"):
        timing = overall[key]
        assert timing["known"] == 1 and timing["unknown"] == 0, timing
        assert timing["total"] == timing["mean"] >= 0, timing
    assert overall["wall_ms"]["total"] == (
        overall["success_wall_ms"]["total"] + overall["error_wall_ms"]["total"]
    ), overall
    for key in ("input_tokens", "output_tokens"):
        assert overall[key]["total"] is None and overall[key]["unknown"] == 2, overall

    # Use deterministic timestamps and a partial record from a second provider.
    for path in (store / "jobs").glob("*/meta.json"):
        job = json.loads(path.read_text())
        if job["state"] == "done":
            job.update(started_ms=20, finished_ms=20)
            job["created_ms"] = None
        else:
            job.update(provider="fixture", state="unknown", created_ms=10,
                       started_ms=15, finished_ms=14, usage={"input_tokens": 0, "output_tokens": 7})
            job.pop("exit", None)
        path.write_text(json.dumps(job))

    assert json.loads(cli("list", "--json"))[-1]["created_ms"] is None
    mixed = json.loads(cli("stats", "--json"))
    overall = mixed["overall"]
    assert overall["jobs"] == 2 and overall["states"] == {"done": 1, "unknown": 1}, overall
    assert overall["unknown_exit"] == 1, overall
    assert overall["start_delay_ms"] == {"known": 1, "unknown": 1, "total": 5, "mean": 5}, overall
    assert overall["wall_ms"] == {"known": 1, "unknown": 1, "total": 0, "mean": 0}, overall
    assert overall["error_wall_ms"]["known"] == overall["error_wall_ms"]["unknown"] == 0, overall
    local = mixed["providers"]["local"]
    fixture = mixed["providers"]["fixture"]
    assert local["jobs"] == fixture["jobs"] == 1, mixed
    assert fixture["states"] == {"unknown": 1} and fixture["unknown_exit"] == 1, fixture
    assert fixture["wall_ms"]["unknown"] == 1 and fixture["wall_ms"]["total"] is None, fixture
    for key, count in (("input_tokens", 0), ("output_tokens", 7)):
        assert local[key]["total"] is None and fixture[key]["total"] == count, mixed
        usage = overall[key]
        assert usage["known"] == usage["unknown"] == 1, usage
        assert usage["total"] == usage["mean"] == count, usage

    rows = {row.split()[0]: row.split()[1:] for row in cli("stats").splitlines()}
    assert "input_tokens=?" in rows["local"] and "input_tokens=0" in rows["fixture"], rows
    assert {"input_tokens=0+?", "output_tokens=7+?", "wall_ms=0+?", "start_delay_ms=5+?",
            "success_wall_ms=0", "error_wall_ms=-"} <= set(rows["overall"]), rows

    # Overflow only the input aggregate. The earlier fixture contributes 0 inputs and 7 outputs.
    maximum = (1 << 64) - 1
    for i, (inputs, outputs) in enumerate(((maximum, maximum - 7), (1, 0))):
        # Have the CLI create the directory with the platform's native access controls.
        record = json.loads(cli("run", "--json", "--provider", "local", "--", sys.executable,
                                "-I", "-c", "pass"))
        directory = store / "jobs" / record["id"]
        job = dict(id=directory.name, provider="large", state="done", exit=0, created_ms=30 - i,
                   usage=dict(input_tokens=inputs, output_tokens=outputs))
        (directory / "meta.json").write_text(json.dumps(job))

    large = json.loads(cli("stats", "--json"))
    overall = large["overall"]
    assert overall["jobs"] == 4 and overall["states"] == {"done": 3, "unknown": 1}, overall
    assert overall["input_tokens"] == {
        "known": 3, "unknown": 1, "total": None, "mean": None, "overflow": True
    }, overall
    assert large["providers"]["large"]["input_tokens"] == {
        "known": 2, "unknown": 0, "total": None, "mean": None, "overflow": True
    }, large
    assert overall["output_tokens"]["total"] == maximum, overall
    assert large["providers"]["fixture"] == fixture, large
    rows = {row.split()[0]: row.split()[1:] for row in cli("stats").splitlines()}
    assert "input_tokens=overflow" in rows["large"], rows
    assert {"input_tokens=overflow+?", f"output_tokens={maximum}+?"} <= set(rows["overall"]), rows

    # With no time window, even records missing creation times still count.
    assert json.loads(cli("stats", "--json", "--provider", "local"))["overall"] == local
    assert json.loads(cli("stats", "--since", "3600", "--json")) == empty
    for args in (("--since",), ("--since", "0"), ("--since", "-2"), ("--since", "5s"),
                 ("--since", "4294967296"), ("--since", "1", "--since", "2"),
                 ("--account",), ("--account", "../x"), ("--account", "a", "--account", "b"),
                 ("--provider",), ("--provider", "bad"), ("--provider", "ssh", "--provider", "local"),
                 ("--json", "--json"), ("--brief",), ("extra",)):
        assert not cli("stats", *args, expected=125), args

    now = time.time_ns() // 1_000_000

    def record(provider, account, age, delay=100, wall=400):
        row = json.loads(cli("run", "--json", "--provider", "local", "--", sys.executable,
                             "-I", "-c", "pass"))
        directory = store / "jobs" / row["id"]
        stamp = now - age
        row.update(account=account, provider=provider, created_ms=stamp, started_ms=stamp + delay,
                   finished_ms=stamp + delay + wall)
        (directory / "meta.json").write_text(json.dumps(row))
        return directory

    record("codex-agent", "lab", 10000)
    record("codex-agent", "lab", 20000, 200, 600)
    record("codex", "lab", 30000)
    record("codex-agent", "elsewhere", 30000)
    record("codex-agent", "lab", 7200000)
    record("codex-agent", "lab", -3600000)
    flags = ("--account", "lab", "--provider", "codex-agent", "--since", "3600")
    selected = json.loads(cli("stats", *flags, "--json"))
    recent = selected["overall"]
    assert selected["providers"] == {"codex-agent": recent} and recent["jobs"] == 2
    assert recent["start_delay_ms"] == {"known": 2, "unknown": 0, "total": 300, "mean": 150}
    assert recent["wall_ms"] == {"known": 2, "unknown": 0, "total": 1000, "mean": 500}
    assert json.loads(cli("stats", *flags[:-2], "--json"))["overall"]["jobs"] == 4
    assert json.loads(cli("stats", *flags[2:], "--json"))["overall"]["jobs"] == 3
    assert json.loads(cli("stats", "--since", "3600", "--account", "lab", "--json"))["overall"]["jobs"] == 3
    lines = cli("stats", *flags).splitlines()
    assert len(lines) == 2 and lines[0].startswith("codex-agent jobs=2 ") and lines[1].startswith("overall jobs=2 ")

    # One pass should give the same totals as separate lookups, including
    # accounts that have been repointed since their earlier jobs ran.
    for extra in ((), ("--provider", "codex-agent")):
        base = ("--since", "3600", *extra)
        report = json.loads(cli("stats", "--by-account", *base, "--json"))
        assert report["overall"] == json.loads(cli("stats", *base, "--json"))["overall"]
        assert set(report) == {"overall", "accounts"}
        assert sorted(report["accounts"]) == ["elsewhere", "lab"]
        for name, summary in report["accounts"].items():
            assert summary == json.loads(cli("stats", *base, "--account", name, "--json"))["overall"]
    assert report["accounts"]["lab"] == recent
    single = json.loads(cli("stats", *flags, "--by-account", "--json"))
    assert single == {"overall": recent, "accounts": {"lab": recent}}
    assert not cli("stats", "--by-account", "--by-account", expected=125)
    assert not cli("health", "--by-account", expected=125)

    # Preserve jobs outside named accounts without creating an alias for
    # malformed data or colliding with a real account named "unassigned".
    record("ssh", "unassigned", 10000)
    record("ssh", "overall", 10000)
    record("ssh", "bad\nname", 10000)
    record("ssh", 7, 10000)
    no_alias = record("ssh", None, 10000) / "meta.json"
    job = json.loads(no_alias.read_text())
    del job["account"]
    no_alias.write_text(json.dumps(job))
    ssh = ("stats", "--by-account", "--provider", "ssh", "--since", "3600")
    groups = json.loads(cli(*ssh, "--json"))
    assert sorted(groups["accounts"]) == ["overall", "unassigned"]
    assert groups["overall"]["jobs"] == 5 and groups["unassigned"]["jobs"] == 3
    assert groups["accounts"]["unassigned"]["jobs"] == 1
    assert [line.split(" jobs=")[0] for line in cli(*ssh).splitlines()] == [
        "account overall", "account unassigned", "unassigned", "overall"]

    # An expired or unrelated abandoned job must not be recovered during a filtered scan.
    for provider, account, age in (("ssh", "lab", 15000), ("codex-agent", "lab", 7200000),
                                   ("codex-agent", "elsewhere", 10000)):
        path = record(provider, account, age) / "meta.json"
        row = json.loads(path.read_text())
        row.update(state="running", exit=None)
        path.write_text(json.dumps(row))
        assert json.loads(cli("stats", *flags, "--json")) == selected
        assert json.loads(cli("stats", "--by-account", *flags, "--json")) == single
        assert json.loads(path.read_text()) == row

    # Known delays span both sides of the p50 and p95 nearest-rank boundaries.
    # Create job records directly so the test makes no provider calls.
    timing = ("stats", "--timings", "--provider", "raft")
    nulls = dict(known=0, p50=None, p95=None)
    blank = dict(jobs=0, start_delay_ms=nulls, wall_ms=nulls, slot_wait_ms=nulls)
    assert json.loads(cli(*timing, "--json")) == dict(overall=blank, providers={})
    assert not cli(*timing, "--timings", expected=125)
    assert not cli("health", "--timings", expected=125)
    for n in range(21):
        key = f"{n:016x}"
        folder = store / "jobs" / key
        folder.mkdir(mode=0o777 if os.name == "nt" else 0o700)
        start = now - 50000 + n
        row = dict(id=key, provider="raft", account="fast", state="done", exit=0,
                   created_ms=now - 50000, started_ms=start, finished_ms=start + 20 - n,
                   wait_slot=60, slot_wait_ms=n // 2)
        if n == 20:
            row.update(account="slow", started_ms=now - 5, finished_ms=now,
                       wait_slot=0, slot_wait_ms=999999)
        (folder / "meta.json").write_text(json.dumps(row))

    rows = json.loads(cli(*timing, "--by-account", "--json", "--since", "3600"))
    fast = dict(jobs=20, start_delay_ms=dict(known=20, p50=9, p95=18),
                wall_ms=dict(known=20, p50=10, p95=19),
                slot_wait_ms=dict(known=20, p50=4, p95=9))
    assert rows["accounts"]["fast"] == fast
    assert rows["accounts"]["slow"] == dict(jobs=1, start_delay_ms=dict(known=1, p50=49995, p95=49995),
                                             wall_ms=dict(known=1, p50=5, p95=5), slot_wait_ms=nulls)
    assert rows["overall"]["start_delay_ms"] == dict(known=21, p50=10, p95=19)
    assert rows["overall"] == json.loads(cli(*timing, "--json"))["providers"]["raft"]
    assert json.loads(cli(*timing, "--account", "fast", "--json"))["overall"] == fast
    text = cli(*timing, "--by-account").splitlines()
    assert len(text) == 3 and text[0].startswith("account fast jobs=20 ")
    assert "start_p50_ms=9 start_p95_ms=18" in text[0] and "wall_p95_ms=19" in text[0]
    assert "slot_p50_ms=- slot_p95_ms=-" in text[1]

    # Timestamps can be unavailable independently. Never subtract a reversed
    # clock, or lose precision in integers beyond the range of a JSON double.
    row.update(started_ms=maximum, created_ms=0, finished_ms=0, slot_wait_ms=-1, wait_slot=10)
    (folder / "meta.json").write_text(json.dumps(row))
    slow = json.loads(cli(*timing, "--account", "slow", "--json"))["overall"]
    assert slow["start_delay_ms"] == dict(known=1, p50=maximum, p95=maximum)
    assert slow["wall_ms"] == slow["slot_wait_ms"] == nulls

    row.update(created_ms=0, started_ms=10, finished_ms=86400000, manual=True)
    (folder / "meta.json").write_text(json.dumps(row))
    slow = json.loads(cli(*timing, "--account", "slow", "--json"))["overall"]
    assert slow["start_delay_ms"]["known"] == 1 and slow["wall_ms"] == nulls
