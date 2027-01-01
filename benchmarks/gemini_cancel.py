"""Measure local cancellation during the longest gap between Gemini pane reads."""
import json
from pathlib import Path
import resource
import runpy
from statistics import median
import sys


def compare(old, new):
    sample = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tests/gemini_cancel.py"))["sample"]

    def cpu():
        usage = resource.getrusage(resource.RUSAGE_CHILDREN)
        return usage.ru_utime + usage.ru_stime

    cases = {"baseline": old, "candidate": new}
    report = dict(samples=3)
    for name, cli in cases.items():
        report[name] = {point: sample(cli, point)[0] for point in ("before", "entering", "capture")}
        assert report[name]["before"] == "before_submission"
    assert report["baseline"]["entering"] == "terminal_input_unconfirmed"
    assert report["baseline"]["capture"] == "terminal_capture_failed"
    assert report["candidate"]["entering"] == report["candidate"]["capture"] == "wait_cancelled"

    samples = {name: [] for name in cases}
    for i in range(report["samples"] + 1):
        order = list(cases) if i % 2 == 0 else list(reversed(cases))
        for name in order:
            start = cpu()
            reason, elapsed = sample(cases[name], "waiting")
            used = (cpu() - start) * 1000
            assert reason == report[name]["capture"]
            report[name]["waiting"] = reason
            if i:
                samples[name].append((elapsed, used))
    for name, runs in samples.items():
        delay, used = map(median, zip(*runs))
        report[name].update(median_cancel_ms=round(delay, 3), median_fixture_cpu_ms=round(used, 3))
    return report


if __name__ == "__main__":
    if len(sys.argv) != 3 or not __debug__:
        sys.exit("Run gemini_cancel.py BASELINE CANDIDATE with assertions enabled")
    print(json.dumps(compare(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))))
