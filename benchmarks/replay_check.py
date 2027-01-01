"""Exercise strict replay of a maximum-size compact receipt offline on Linux."""
from base64 import b64encode
from hashlib import sha256
import json
from pathlib import Path
import resource
from statistics import median
import subprocess
import sys
import tempfile
import time


JOB = "0123456789abcdef"
OUT = bytes(range(256)) * 4096
ERR = b"diagnostic\x00\xff" + OUT[12:]


def receipt():
    fields = dict(job=JOB, exit=0, o=b64encode(OUT).decode(), od=0, e=b64encode(ERR).decode(), ed=0)
    body = "\n".join(map(str, fields.values())).encode()
    fields["h"] = b64encode(sha256(body).digest()).decode()
    return json.dumps(fields).encode()


def cpu():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def save_files(root, env, job, before, after):
    destination = root / "artifact.zip"
    metrics = root / "rss"
    stats = {}
    for name, binary in (("redirect", before), ("save", after)):
        args = ["/usr/bin/time", "-o", metrics, "-f", "%M", binary, "result", JOB]
        args += ["--require-complete"] if name == "redirect" else ["--save-stdout", destination]
        samples = []
        for _ in range(4):
            # Use a new file for every sample. Discard legacy diagnostics so
            # the terminal's speed does not influence either measurement.
            # Use the same blocking wait for both. A timed wait can sleep
            # longer than the whole command when no pipe needs draining.
            with (destination.open("xb") if name == "redirect" else tempfile.TemporaryFile(dir=root)) as stream:
                start_cpu = cpu()
                start = time.perf_counter()
                result = subprocess.run(args, cwd=root, env=env, stdin=subprocess.DEVNULL,
                                        stdout=stream, stderr=subprocess.DEVNULL)
                elapsed = (time.perf_counter() - start) * 1000
                used = (cpu() - start_cpu) * 1000
                assert stream.tell() == (len(OUT) if name == "redirect" else 0)
            assert result.returncode == 0 and destination.read_bytes() == OUT
            samples.append((used, elapsed, int(metrics.read_text())))
            destination.unlink()
        used, elapsed, rss = map(median, zip(*samples[1:]))
        stats[name] = dict(median_cli_and_launcher_cpu_ms=round(used, 3), median_wall_ms=round(elapsed, 3),
                           median_cli_peak_kib=rss)

    # The caller's redirection takes effect before verification. Use only a
    # disposable sentinel file to demonstrate the difference on a bad receipt.
    sentinel = b"keep"
    destination.write_bytes(sentinel)
    args = [after, "result", JOB, "--save-stdout", destination]
    failed = subprocess.run(args, env=env, cwd=root, capture_output=True, timeout=10)
    assert failed.returncode == 125 and not failed.stdout and destination.read_bytes() == sentinel
    (job / "stderr").write_bytes(b"!" + ERR[1:])
    with destination.open("wb") as stream:
        failed = subprocess.run([before, "result", JOB, "--require-complete"], cwd=root, env=env,
                                stdout=stream, stderr=subprocess.PIPE, timeout=10)
    assert failed.returncode == 125 and destination.read_bytes() == b""
    destination.unlink()
    failed = subprocess.run(args, env=env, cwd=root, capture_output=True, timeout=10)
    assert failed.returncode == 125 and not failed.stdout and not destination.exists()
    assert not list(root.glob(".sf-*"))
    return dict(stdout_bytes=len(OUT), stderr_bytes=len(ERR), samples=3, kept_existing=True,
                rejected_changed=True, **stats)


def check(binary, candidate, payload, checked, save=False):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        job = root / "jobs" / JOB
        job.parent.mkdir(mode=0o700)
        job.mkdir(mode=0o700)
        meta = job / "meta.json"
        meta.write_text(json.dumps(dict(id=JOB, provider="codex-agent", mode="agent",
                                        state="unknown", exit=None, tail=len(OUT))))
        env = dict(HOME=tmp, PATH=tmp, STRATO_STATE=tmp)

        def run(args, data=b""):
            return subprocess.run(args, input=data, env=env, cwd=tmp, capture_output=True, timeout=10)

        result = run([binary, "collect", JOB, "-", "--json"], payload)
        assert result.returncode == 0 and not result.stderr
        saved = meta.read_bytes()
        row = json.loads(saved)
        assert row == json.loads(result.stdout) and row["state"] == "done"
        assert ("logs_sha256" in row) == checked
        if checked:
            hashes = "\n".join((JOB, "0", sha256(OUT).hexdigest(), sha256(ERR).hexdigest()))
            assert row["logs_sha256"] == sha256(hashes.encode()).hexdigest()

        if save:
            return save_files(root, env, job, binary, candidate)
        args = [binary, "result", JOB, "--require-complete"]
        # The candidate must also replay completed jobs saved by v0.3.31.
        result = run([candidate, *args[1:]])
        assert result.returncode == 0 and (result.stdout, result.stderr) == (OUT, ERR)
        metrics = root / "rss"
        samples = []
        for _ in range(4):
            start_cpu = cpu()
            start = time.perf_counter()
            result = run(["/usr/bin/time", "-o", metrics, "-f", "%M", *args])
            elapsed = (time.perf_counter() - start) * 1000
            used = (cpu() - start_cpu) * 1000
            assert result.returncode == 0 and (result.stdout, result.stderr) == (OUT, ERR)
            samples.append((used, elapsed, int(metrics.read_text())))
        used, elapsed, rss = map(median, zip(*samples[1:]))

        rejected = 0
        for name, data in (("stdout", OUT[:-1]), ("stdout", OUT + b"!"),
                           ("stderr", b"!" + ERR[1:]), ("stderr", b"")):
            stream = job / name
            stream.write_bytes(data)
            result = run(args)
            plain = run(args[:-1])
            expected = (data, ERR) if name == "stdout" else (OUT, data)
            assert plain.returncode == 0 and (plain.stdout, plain.stderr) == expected
            if checked:
                assert result.returncode == 125 and not result.stdout
                assert b"log" in result.stderr and b"diagnostic" not in result.stderr
                rejected += 1
            else:
                assert result.returncode == 0 and (result.stdout, result.stderr) == expected
            assert meta.read_bytes() == saved and stream.read_bytes() == data
            stream.write_bytes(OUT if name == "stdout" else ERR)
        return dict(rejected=rejected, meta_bytes=len(saved), files=len(list(job.iterdir())),
                    median_cli_and_launcher_cpu_ms=round(used, 3), median_wall_ms=round(elapsed, 3),
                    median_cli_peak_kib=rss)


if __name__ == "__main__":
    if not __debug__ or sys.argv[3:] not in ([], ["--save"]):
        sys.exit("Run replay_check.py BASELINE CANDIDATE [--save] with assertions enabled")
    baseline, candidate = [Path(arg).resolve(strict=True) for arg in sys.argv[1:3]]
    packet = receipt()
    if sys.argv[3:]:
        print(json.dumps(check(baseline, candidate, packet, True, save=True)))
        sys.exit(0)
    before = check(baseline, candidate, packet, False)
    after = check(candidate, candidate, packet, True)
    assert before["files"] == after["files"]
    assert 0 < after["meta_bytes"] - before["meta_bytes"] <= 96
    print(json.dumps(dict(strict_replay_bytes=len(OUT) + len(ERR), mutations=4, samples=3,
                          baseline=before, candidate=after)))
