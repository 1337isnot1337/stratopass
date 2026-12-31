"""Time offline account validation. Compare builds that support --account."""
import argparse
import json
import os
from pathlib import Path
import resource
from statistics import median
import subprocess
import tempfile
import time


def measure(binary, rows, root):
    manifest = root / "batch.json"
    names = list(rows)
    chosen = [names[i % len(names)] for i in range(256)]
    manifest.write_text(json.dumps([["--account", name, "--", "true"] for name in chosen]))
    config = root / "accounts.json"
    config.write_text(json.dumps({"accounts": rows}))
    config.chmod(0o600)
    env = dict(HOME=str(root), PATH=os.defpath, STRATO_ACCOUNTS=str(config),
               STRATO_STATE=str(root / "state"), STRATO_CONFIG=str(root / "profiles.json"))
    start = time.monotonic_ns()
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    result = subprocess.run([binary, "batch", manifest, "--dry-run", "--json"], env=env,
                            capture_output=True, check=True, timeout=10)
    wall = (time.monotonic_ns() - start) / 1e6
    end = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = (end.ru_utime - usage.ru_utime + end.ru_stime - usage.ru_stime) * 1000
    plans = json.loads(result.stdout)
    if ([p["account"] for p in plans] != chosen or
            any(p["state"] != "planned" or p["provider"] != "ssh" for p in plans) or
            (root / "state").exists()):
        raise ValueError("account preflight changed the plan or wrote job state")
    return wall, cpu


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path, nargs="+")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        for size in (11, 256):
            rows = {f"node{i}": {"provider": "ssh", "workspace": f"host{i}"} for i in range(size)}
            results = {p.resolve(strict=True): [] for p in args.binary}
            for trial in range(4):
                for binary in list(results)[::1 if trial % 2 else -1]:
                    sample = measure(binary, rows, Path(directory))
                    if trial:
                        results[binary].append(sample)
            for binary, samples in results.items():
                wall, cpu = map(median, zip(*samples))
                print(json.dumps(dict(binary=str(binary), accounts=size, commands=256,
                                      median_wall_ms=round(wall, 3), median_cpu_ms=round(cpu, 3))))


if __name__ == "__main__":
    main()
