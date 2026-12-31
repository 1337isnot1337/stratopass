"""Time offline account validation for builds supporting --account, in argument order.
Probe counts include one CLI warmup excluded from each median.
"""
import argparse
from contextlib import ExitStack
import fcntl
import json
import os
from pathlib import Path
import resource
from statistics import median
import subprocess
import tempfile
import time


class BenchmarkParser(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally echoes unrecognized arguments verbatim.
        super().error("invalid account benchmark arguments")


def environment(root, rows):
    root.mkdir(mode=0o700)
    config = root / "accounts.json"
    config.write_text(json.dumps({"accounts": rows}))
    config.chmod(0o600)
    return dict(HOME=str(root), PATH=os.defpath, STRATO_ACCOUNTS=str(config),
                STRATO_STATE=str(root / "state"), STRATO_CONFIG=str(root / "profiles.json"))


def measure(binary, command, env):
    start = time.monotonic_ns()
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    result = subprocess.run([binary, *command], env=env, stdin=subprocess.DEVNULL,
                            capture_output=True, check=True, timeout=10)
    wall = (time.monotonic_ns() - start) / 1e6
    end = resource.getrusage(resource.RUSAGE_CHILDREN)
    if result.stderr:
        raise ValueError("unexpected account benchmark stderr")
    cpu = (end.ru_utime - usage.ru_utime + end.ru_stime - usage.ru_stime) * 1000
    return json.loads(result.stdout), (wall, cpu)


def compare(binaries, root, size, fixture, locks):
    rows = {f"node{i}": {"provider": "ssh", "workspace": f"host{i}"} for i in range(size)}
    if fixture == "batch":
        manifest = root / "batch.json"
        names = list(rows)
        chosen = [names[i % len(names)] for i in range(256)]
        manifest.write_text(json.dumps([["--account", name, "--", "true"] for name in chosen]))
        command = ["batch", manifest, "--dry-run", "--json"]
        details = dict(commands=len(chosen))
    else:
        # Inventory probes slots even without a quota adapter. Omit the adapter
        # to isolate lock and identity costs from process and snapshot overhead.
        pins = 1 if fixture == "shared" else size
        for i, row in enumerate(rows.values()):
            row["identity"] = f"{i % pins:064x}"
        occupied = list(rows)[:10 if size == 256 else 1]
        command = ["accounts", "--json"]
        details = dict(fixture=fixture, identities=pins, occupied=len(occupied))

    # Each build must create its own slots on warmup.
    results = {p: [] for p in binaries}
    environments = {p: environment(root / str(i), rows) for i, p in enumerate(results)}
    for trial in range(4):
        if fixture != "batch":
            expected = {name: dict(provider="ssh", state="unavailable", quota_checked=False,
                                   busy=trial > 0 and name in occupied) for name in rows}
        for binary in list(results)[::1 if trial % 2 else -1]:
            env = environments[binary]
            output, sample = measure(binary, command, env)
            if Path(env["STRATO_STATE"]).exists():
                raise ValueError("account preflight wrote job state")
            if fixture == "batch":
                if ([p["account"] for p in output] != chosen or
                        any(p["state"] != "planned" or p["provider"] != "ssh" for p in output)):
                    raise ValueError("account preflight changed the plan")
            else:
                slots = Path(env["HOME"]) / ".slots"
                if (output != expected or
                        {p.stem for p in slots.glob("node*.lock")} != rows.keys() or
                        len(list(slots.glob(".pin-*.lock"))) != pins):
                    raise ValueError("unexpected pinned inventory or slot count")
                if trial == 0:
                    # Lock only aliases after warmup so peers sharing a pin stay idle.
                    for name in occupied:
                        held = locks.enter_context((slots / f"{name}.lock").open("r+b"))
                        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            results[binary].append(sample)
    for index, probes in enumerate(results.values(), start=1):
        samples = probes[1:]
        wall, cpu = map(median, zip(*samples))
        print(json.dumps(dict(binary=f"build-{index}", accounts=size, **details,
                              probes=len(probes), samples=len(samples),
                              median_wall_ms=round(wall, 3), median_cpu_ms=round(cpu, 3))))


def main():
    parser = BenchmarkParser(prog="accounts.py", description=__doc__)
    parser.add_argument("--pinned-fixture", action="store_true",
                        help="time offline inventory with distinct and shared pins instead of batch plans")
    parser.add_argument("binary", type=Path, nargs="+")
    args = parser.parse_args()
    binaries = [p.resolve(strict=True) for p in args.binary]
    if len(set(binaries)) != len(binaries):
        parser.exit(2, "account benchmark requires distinct executable paths\n")
    fixtures = ("distinct", "shared") if args.pinned_fixture else ("batch",)
    for size in (11, 256):
        for fixture in fixtures:
            with tempfile.TemporaryDirectory() as directory, ExitStack() as locks:
                compare(binaries, Path(directory).resolve(), size, fixture, locks)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except subprocess.TimeoutExpired:
        raise SystemExit("account benchmark probe timed out") from None
    except Exception:
        # Paths, command lines and untrusted child output can all appear in exceptions.
        raise SystemExit("account benchmark failed") from None
