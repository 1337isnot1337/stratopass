"""Compare SSH input and output delivery on Linux with two trusted builds, offline.

Run input_transfer_cost.py BASELINE CANDIDATE. Add --framed to check SSH
capture with source files, scripts and binary input. Use --output for large captures. Discard one warmup per build
and alternate their order for three trials. Wall and child CPU times cover
the CLI, a local SSH shim that buffers the request, and the real wrapper and
workload. Wire counts include the remote command, stdin and both reply streams
before SSH framing, encryption or compression. No network latency is simulated.

CLI VmHWM is sampled at request EOF. Remote maxrss covers the largest single
process among the fresh shim's descendants. The two peaks can occur separately.
The 64 KiB controls use ordinary SSH with raw --stdin or a synthetic Bash
argument. Timing includes the Base64 decoding pipeline and excludes fixture setup.
"""
from base64 import b64encode
from hashlib import sha256, shake_256
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
import time


SIZE = 1024 * 1024
SAMPLES = 3
PROGRAM = r"""import hashlib, sys
data = sys.stdin.buffer.read()
sys.stdout.buffer.write(b'out\0' + hashlib.sha256(data).digest())
sys.stderr.buffer.write(b'err\xff' + len(data).to_bytes(8, 'little'))
raise SystemExit(23)
"""
SSH = r"""
import json, os, resource, subprocess, sys
if sys.argv[-3:-1] != ["--", "synthetic"]:
    sys.exit(1)
# A second dispatch must fail before starting the workload.
with open("wire", "x") as counts:
    cmd = sys.argv[-1]
    request = sys.stdin.buffer.read()
    parent = f"/proc/{os.getppid()}"
    if not os.path.samefile(parent + "/exe", os.environ["CLI"]):
        sys.exit(1)
    with open(parent + "/status") as status:
        rss = next(int(line.split()[1]) for line in status if line.startswith("VmHWM:"))
    r = subprocess.run(["/bin/sh", "-c", cmd], input=request, capture_output=True, timeout=15)
    remote = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    job = json.loads(r.stdout)["job"] if r.returncode == 0 else "-"
    print(len(os.fsencode(cmd)), len(request), len(r.stdout), len(r.stderr), rss, remote, job, file=counts)
sys.stdout.buffer.write(r.stdout)
sys.stderr.buffer.write(r.stderr)
sys.exit(r.returncode)
"""


def child_cpu_ms():
    import resource
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return (usage.ru_utime + usage.ru_stime) * 1000


def sample(binary, data, mode):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        # The isolated PATH never falls back to a real SSH client.
        (root / "python3").symlink_to(sys.executable)
        ssh = root / "ssh"
        ssh.write_text(f"#!{sys.executable} -IS\n" + SSH)
        ssh.chmod(0o700)
        env = dict(HOME=tmp, TMPDIR=tmp, PATH=tmp, STRATO_STATE=str(root / "state"), CLI=str(binary))
        args = [binary, "run", "--provider", "ssh", "-w", "synthetic", "--timeout", "10"]
        program = ["python3", "-I", "-c", PROGRAM]
        capture = mode in ("capture", "script", "duplex", "files", "output")
        if capture:
            args.extend(["--capture", str(SIZE) if mode == "output" else "64"])
        else:
            (root / "timeout").symlink_to("/usr/bin/timeout")
        if mode == "output":
            # The file is already on the stand-in VM. Only its bytes come back.
            (root / "build.out").write_bytes(data)
            program = "import sys;sys.stdout.buffer.write(open('build.out','rb').read());sys.exit(23)"
            args.extend(["--", "python3", "-I", "-c", program])
            payload = b""
        elif mode == "files":
            (root / "source.cpp").write_bytes(data)
            reader = PROGRAM.replace("sys.stdin.buffer.read()", "open('source.cpp', 'rb').read()")
            args.extend(["--file", "source.cpp", "--", "python3", "-I", "-c", reader])
            payload = b""
        elif mode == "duplex":
            table, runtime = data[:len(data) // 2], data[len(data) // 2:]
            script = PROGRAM.replace("sys.stdin.buffer.read()", "bytes.fromhex('" + table.hex()
                                     + "') + sys.stdin.buffer.read()")
            (root / "program.py").write_text(script)
            args.extend(["--python", "program.py", "--stdin", "-"])
            payload = runtime
        elif mode == "script":
            script = PROGRAM.replace("sys.stdin.buffer.read()", "bytes.fromhex('" + data.hex() + "')")
            args.extend(["--python", "-"])
            payload = script.encode()
        elif mode == "bash_argv":
            # Only synthetic data may appear in argv. Keep the same binary reader.
            encoded = b64encode(data).decode("ascii")
            script = f'printf %s {encoded} | /usr/bin/base64 -d | "$@"'
            args.extend(["--", "/bin/bash", "-c", script, "bash", *program])
            payload = b""
        else:
            args.extend(["--stdin", "-", "--", *program])
            payload = data
        before = child_cpu_ms()
        start = time.perf_counter()
        result = subprocess.run(args, cwd=tmp, env=env, input=payload, capture_output=True, timeout=55)
        wall = (time.perf_counter() - start) * 1000
        cpu = child_cpu_ms() - before

        expected = (23, b"out\0" + sha256(data).digest(), b"err\xff" + len(data).to_bytes(8, "little"))
        if mode == "output":
            expected = (23, data, b"")
        if (result.returncode, result.stdout, result.stderr) != expected:
            raise ValueError("incorrect program result")
        job, = (root / "state" / "jobs").iterdir()
        meta = json.loads((job / "meta.json").read_bytes())
        if (meta["id"] != job.name or meta.get("capture", False) is not capture
                or meta["state"] != "failed" or meta["exit"] != 23):
            raise ValueError("incorrect job metadata")
        *metrics, receipt = (root / "wire").read_text().split()
        command, stdin, stdout, stderr, rss, remote = map(int, metrics)
        if min(command, stdout, rss, remote) <= 0:
            raise ValueError("invalid SSH measurements")
        if capture:
            if (receipt != job.name or meta["stdout_dropped"] != 0 or meta["stderr_dropped"] != 0
                    or not stdin or stderr or command >= 512):
                raise ValueError("invalid capture traffic")
        elif (receipt != "-" or stdin != len(payload)
              or (stdout, stderr) != (len(expected[1]), len(expected[2]))):
            raise ValueError("invalid raw traffic")
        return wall, cpu, rss, remote, (command, stdin, stdout + stderr)


def compare(builds, data, mode="capture"):
    rows = {name: [] for name in builds}
    for trial in range(SAMPLES + 1):
        for name in reversed(builds) if trial % 2 else builds:
            result = sample(builds[name], data, mode)
            if trial:
                rows[name].append(result)
    report = {}
    for name, samples in rows.items():
        wall, cpu, rss, remote, sizes = zip(*samples)
        # Job IDs vary between trials but occupy a fixed number of bytes.
        if len(set(sizes)) != 1:
            raise ValueError("inconsistent wire size")
        cmd, stdin, reply = sizes[0]
        report[name] = dict(median_wall_ms=round(median(wall), 3), median_cpu_ms=round(median(cpu), 3),
                            median_cli_hwm_at_eof_kib=median(rss), median_remote_maxrss_kib=median(remote),
                            command_bytes=cmd, stdin_bytes=stdin, response_bytes=reply,
                            wire_bytes=cmd + stdin + reply)
    report["wire_bytes_saved"] = report["baseline"]["wire_bytes"] - report["candidate"]["wire_bytes"]
    return report


if __name__ == "__main__":
    framed = sys.argv[3:] == ["--framed"]
    output = sys.argv[3:] == ["--output"]
    if sys.platform != "linux" or not (len(sys.argv) == 3 or framed or output):
        sys.exit("Linux usage: input_transfer_cost.py BASELINE CANDIDATE [--framed|--output]")
    os.umask(0o077)
    try:
        base, new = (Path(arg).resolve(strict=True) for arg in sys.argv[1:3])
        if base.samefile(new):
            sys.exit("Use two distinct builds")
        builds = dict(baseline=base, candidate=new)
        binary = shake_256(b"stratopass-stdin").digest(SIZE)
        if framed or output:
            src = Path(__file__).resolve().parents[1] / "src"
            code = b"".join(p.read_bytes() for p in sorted(src.glob("*.cpp")))
            if not 100000 <= len(code) < SIZE:
                raise ValueError("expected a StratoPass source checkout")
        if output:
            report = dict(transport="mock_ssh", samples=SAMPLES, capture_bytes=SIZE, cpp_bytes=len(code),
                          sources=compare(builds, code, "output"),
                          random_1m=compare(builds, binary, "output"),
                          zeros_1m=compare(builds, bytes(SIZE), "output"))
            for case, ratio in (("sources", 2), ("zeros_1m", 100)):
                if report[case]["candidate"]["response_bytes"] * ratio >= report[case]["baseline"]["response_bytes"]:
                    raise ValueError("expected smaller reply for " + case)
            raw = report["random_1m"]
            if raw["candidate"]["response_bytes"] != raw["baseline"]["response_bytes"] or raw["wire_bytes_saved"] < -256:
                raise ValueError("unexpected binary overhead")
            print(json.dumps(report, separators=(",", ":")))
            sys.exit(0)
        if framed:
            # A generated Python script containing a lookup table.
            table = binary[:256 * 1024]
            report = dict(transport="mock_ssh", samples=SAMPLES, capture_bytes=64,
                          cpp_bytes=len(code), table_bytes=len(table),
                          files=compare(builds, code, "files"),
                          script=compare(builds, table, "script"),
                          duplex=compare(builds, table + binary[len(table):2 * len(table)], "duplex"),
                          random_32k=compare(builds, binary[:32768]),
                          random_1m=compare(builds, binary),
                          mixed_1m=compare(builds, binary[:SIZE // 2] + bytes(range(256)) * (SIZE // 512)),
                          repeated_1m=compare(builds, bytes(range(256))*(SIZE//256)))
            for key in ("files", "script", "duplex", "random_32k", "mixed_1m", "repeated_1m"):
                if report[key]["wire_bytes_saved"] * 10 < report[key]["baseline"]["wire_bytes"]:
                    raise ValueError("expected smaller requests for " + key)
            if report["random_1m"]["wire_bytes_saved"] < 0:
                raise ValueError("random input grew")
            print(json.dumps(report, separators=(",", ":")))
            sys.exit(0)
        repeated = bytes(range(256)) * (SIZE // 256)
        split = SIZE * 7 // 8
        report = dict(transport="mock_ssh", samples=SAMPLES, input_bytes=SIZE, capture_bytes=64,
                      random=compare(builds, binary),
                      mixed=compare(builds, binary[:split] + repeated[split:]),
                      compressible=compare(builds, repeated))
        # Include NUL even in the one-byte case. Cross the prefilled pipe and raw suffix cutoffs.
        probe = b"\0\xff\n" + binary[:65536 - 3]
        report["capture_by_input_bytes"] = {n: compare(builds, probe[:n]) for n in (1, 512, 513, 65536)}
        report["uncaptured_65536"] = {mode: compare(builds, probe, mode) for mode in ("bash_argv", "stdin")}
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError):
        sys.exit("SSH benchmark failed")
    print(json.dumps(report, separators=(",", ":")))
    # Check deterministic byte counts only. CPU and wall time vary with runner load.
    for case, minimum in (("random", 300000), ("mixed", 140000), ("compressible", -512)):
        if report[case]["wire_bytes_saved"] < minimum:
            sys.exit(f"SSH input wire regression: {case}")
