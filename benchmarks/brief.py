"""Measure status and result output from a single StratoPass executable offline.

Seed private, synthetic job records. No jobs or providers run. For each command
count stdout plus stderr, including newlines. Default status prints a summary.
Default result replays retained logs or reports an unknown outcome on stderr.
Savings are signed differences after switching to --brief. They can be
negative for quiet programs. Brief output omits log contents and diagnostics.

--tokens also counts visible text with a cached tiktoken o200k_base vocabulary.
Tokenize stdout and stderr separately. Model each non-UTF-8 stream as unwrapped
Base64 and flag it in the report. Byte counts always use the original bytes.
Counts exclude tool framing, instructions and reasoning. Billing may differ.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


class Mismatch(Exception):
    """A check failure containing only fixture names and fixed command labels."""


def offline_encoding():
    from unittest.mock import patch
    try:
        import tiktoken
    except ImportError:
        raise SystemExit("--tokens requires tiktoken to be installed") from None

    # The standard tiktoken loader calls read_file only on a cache miss.
    missing = SystemExit("--tokens requires o200k_base cached locally. Downloads are disabled.")
    with patch("tiktoken.load.read_file", side_effect=missing):
        return tiktoken.get_encoding("o200k_base")


def measure(streams, encoding):
    counts = {"bytes": sum(map(len, streams))}
    binary = []
    if encoding is not None:
        from base64 import b64encode
        tokens = 0
        for name, data in zip(("stdout", "stderr"), streams):
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                binary.append(name)
                text = b64encode(data).decode("ascii")
            tokens += len(encoding.encode_ordinary(text))
        counts["tokens"] = tokens
    return counts, binary


def fixtures():
    local = dict(provider="local", mode="local")
    ssh = dict(provider="ssh", mode="direct", workspace="build", capture=True)
    block = bytes(range(256)) * 16
    # Explicit wire examples distinguish absent exits, zero counts and real exit 125.
    return (
        ("completed", dict(local, state="done", exit=0),
         b"384 records processed\n", b"", b"done\t0\n"),
        ("unknown", dict(ssh, state="unknown", exit=None,
                         message="SSH did not deliver a complete capture receipt"),
         None, None, b"unknown\t-\n"),
        ("full_capture", dict(ssh, state="done", exit=0, stdout_dropped=0, stderr_dropped=0),
         block, block[::-1], b"done\t0\n"),
        ("partial_capture", dict(ssh, state="done", exit=0, stdout_dropped=61440, stderr_dropped=0),
         block, b"1 warning\n", b"done\t0\t61440\t0\n"),
        ("failed", dict(local, state="failed", exit=23, message="Local command failed"),
         b"checking inputs\n", b"invalid record at line 17\n", b"failed\t23\n"),
        ("counts_only", dict(ssh, state="failed", exit=125, tail=0,
                             stdout_dropped=1048576, stderr_dropped=73),
         b"", b"", b"failed\t125\t1048576\t73\n"),
    )


def compare(candidate, encoding=None, batch_check=False):
    cases = {}
    base64_streams = {}
    with tempfile.TemporaryDirectory(prefix="stratopass brief ") as tmp:
        root = Path(tmp).resolve()
        state = root / "state"
        env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH")
               if k in os.environ}
        env.update(HOME=tmp, USERPROFILE=tmp, LOCALAPPDATA=tmp, PATH=tmp, STRATO_STATE=str(state),
                   TMPDIR=tmp, TEMP=tmp, TMP=tmp)

        def checked(label, args, code, stdout, stderr=b""):
            # Bound reads even if a broken candidate writes unexpected logs.
            with tempfile.TemporaryFile(dir=root) as out, tempfile.TemporaryFile(dir=root) as err:
                proc = subprocess.run([candidate, *args], cwd=root, env=env, timeout=10,
                                      stdin=subprocess.DEVNULL, stdout=out, stderr=err)
                if proc.returncode != code:
                    raise Mismatch(f"{label} expected exit {code}, got {proc.returncode}")
                out.seek(0)
                err.seek(0)
                actual = out.read(len(stdout) + 1), err.read(len(stderr) + 1)
                if actual != (stdout, stderr):
                    raise Mismatch(f"{label} returned unexpected output")
                sizes, binary = measure(actual, encoding)
                if binary:
                    base64_streams[label] = binary
                return sizes

        if batch_check:
            # Same manifest and validation. Count only visible stdout and stderr.
            count = 256
            manifest = root / "batch.json"
            row = ["--provider", "local", "--", "never-run"]
            manifest.write_text(json.dumps([row] * count), encoding="ascii")
            plan = dict(provider="local", mode="local", workspace="", timeout=900, tail=4096,
                        script=False, argc=1, state="planned", exit=None)
            wire = json.dumps([plan] * count, sort_keys=True, separators=(",", ":")).encode("ascii") + b"\n"
            full = checked("batch plans", ["batch", manifest, "--dry-run", "--json"], 0, wire)
            small = checked("batch check", ["batch", manifest, "--check"], 0, b"planned\t256\n")
            if state.exists():
                raise Mismatch("batch preflight created job state")
            batch = dict(rows=count, dry_run_json=full, check=small,
                         saved={unit: full[unit] - small[unit] for unit in full})

        # Let the CLI set private permissions on the state and jobs directories.
        checked("empty history", ["list", "--json"], 0, b"[]\n")
        for index, (name, fields, out, err, brief) in enumerate(fixtures(), 1):
            job = f"{index:016x}"
            directory = state / "jobs" / job
            directory.mkdir(mode=0o700)
            meta = dict(id=job, timeout=120, tail=4096, script=False, argc=3,
                        created_ms=1700000000000, started_ms=1700000000010, finished_ms=1700000001372)
            meta.update(fields)
            record = json.dumps(meta, sort_keys=True, separators=(",", ":")).encode("ascii") + b"\n"
            (directory / "meta.json").write_bytes(record)
            (directory / "worker.lock").touch(mode=0o600)
            outcome, code = meta["state"], meta["exit"]
            if code is None:
                out, err = b"", f"{job} {outcome} {meta['message']}\n".encode("ascii")
            else:
                (directory / "stdout").write_bytes(out)
                (directory / "stderr").write_bytes(err)

            summary = f"{job}\t{meta['provider']}\t{outcome}\t{json.dumps(code)}\n"
            if "message" in meta:
                summary += meta["message"] + "\n"
            row = dict(state=outcome, exit=code, stdout_dropped=meta.get("stdout_dropped"),
                       stderr_dropped=meta.get("stderr_dropped"))
            for action, rc, streams in (("status", 0, (summary.encode("ascii"), b"")),
                                        ("result", 125 if code is None else code, (out, err))):
                label = f"{name} {action}"
                command = [action, job]
                small = checked(label + " --brief", [*command, "--brief"], rc, brief)
                full = checked(label + " --json", [*command, "--json"], rc, record)
                normal = checked(label, command, rc, *streams)
                row[f"{action}_returncode"] = rc
                row[action] = {}
                for unit, value in small.items():
                    row[action].update({
                        f"brief_{unit}": value,
                        f"json_{unit}": full[unit],
                        f"default_{unit}": normal[unit],
                        f"saved_vs_json_{unit}": full[unit] - value,
                        f"saved_vs_default_{unit}": normal[unit] - value,
                    })
            cases[name] = row

    totals = {}
    for action in ("status", "result"):
        counts = [case[action] for case in cases.values()]
        totals[action] = {key: sum(row[key] for row in counts) for key in counts[0]}
    report = dict(cases=cases, totals=totals)
    if batch_check:
        report["batch_check"] = batch
    if encoding is not None:
        report.update(encoding=encoding.name, base64_streams=base64_streams,
                      token_input="Separate UTF-8 streams with Base64 for the listed binary streams")
    return report


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Expected brief.py CANDIDATE [--tokens] [--batch-check]\n")


if __name__ == "__main__":
    parser = Parser(prog="brief.py", description=__doc__, allow_abbrev=False)
    parser.add_argument("candidate", type=Path, help="path to the StratoPass executable")
    parser.add_argument("--tokens", action="store_true", help="count tokens using cached o200k_base offline")
    parser.add_argument("--batch-check", action="store_true", help="also compare 256 dry-run plans with --check")
    args = parser.parse_args()
    try:
        report = compare(args.candidate.resolve(strict=True), offline_encoding() if args.tokens else None,
                         batch_check=args.batch_check)
        print(json.dumps(report, separators=(",", ":")))
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except Mismatch as error:
        raise SystemExit(str(error)) from None
    except subprocess.TimeoutExpired:
        raise SystemExit("Brief benchmark timed out") from None
    except Exception as error:
        # Never echo candidate output, paths or environment values.
        raise SystemExit(f"Brief benchmark failed ({type(error).__name__})") from None
