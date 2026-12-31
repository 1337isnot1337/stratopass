"""Exercise stats with an isolated job history and no remote providers."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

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
