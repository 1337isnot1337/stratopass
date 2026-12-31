"""Compare two Linux CLIs supervising an idle local command, baseline first.

Voluntary context switches of the CLI's main thread are a proxy for wakeups.
The command connects after startup and stays blocked until both snapshots
are taken. Launch, output delivery and exit are outside the measurement.
"""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time


COMMAND = """
import socket
with socket.socket(socket.AF_UNIX) as gate:
    gate.settimeout(8)
    gate.connect("gate")
    if gate.recv(1) != b"x":
        raise SystemExit(1)
print("finished")
"""


def switches(pid):
    for line in Path(f"/proc/{pid}/status").read_bytes().splitlines():
        if line.startswith(b"voluntary_ctxt_switches:"):
            return int(line.split()[1])
    raise ValueError("missing voluntary context switch counter")


def sample(binary):
    # Keep the socket name short even on runners with a long TMPDIR.
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp, socket.socket(socket.AF_UNIX) as gate:
        root = Path(tmp)
        state = root / "state"
        env = dict(HOME=tmp, PATH=os.defpath, STRATO_STATE=str(state))
        gate.bind(str(root / "gate"))
        gate.listen(1)
        gate.settimeout(5)
        args = [binary, "run", "--json", "--provider", "local", "--timeout", "10", "--",
                sys.executable, "-I", "-S", "-c", COMMAND]
        with subprocess.Popen(args, cwd=root, env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as cli:
            try:
                with gate.accept()[0] as peer:
                    peer.settimeout(2)
                    job, = (state / "jobs").iterdir()
                    meta = job / "meta.json"
                    if json.loads(meta.read_bytes())["state"] != "running":
                        raise ValueError("local command did not start")
                    before = switches(cli.pid)
                    start = time.monotonic()
                    time.sleep(1.5)
                    delta = switches(cli.pid) - before
                    elapsed = time.monotonic() - start
                    peer.sendall(b"x")
                out, err = cli.communicate(timeout=5)
            finally:
                if cli.returncode is None:
                    cli.kill()

        report = json.loads(out)
        if (cli.returncode or err or delta < 0 or report["provider"] != "local" or
                report["id"] != job.name or report["state"] != "done" or report["exit"] != 0 or
                json.loads(meta.read_bytes()) != report or (job / "stdout").read_bytes() != b"finished\n" or
                (job / "stderr").read_bytes()):
            raise ValueError("unexpected idle command result")
        return dict(idle_ms=round(elapsed * 1000, 2), voluntary_switches=delta,
                    switches_per_s=round(delta / elapsed, 2))


def main():
    if len(sys.argv) != 3:
        raise SystemExit("usage: idle.py BASELINE CANDIDATE")
    if sys.platform != "linux":
        raise SystemExit("idle benchmark requires Linux procfs")
    baseline, candidate = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
    if baseline.samefile(candidate):
        raise SystemExit("idle benchmark requires distinct executables")
    old, new = sample(baseline), sample(candidate)
    saved = old["voluntary_switches"] - new["voluntary_switches"]
    print(json.dumps(dict(baseline=old, candidate=new, switches_saved=saved), separators=(",", ":")))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except (TimeoutError, subprocess.TimeoutExpired):
        raise SystemExit("idle benchmark timed out") from None
    except Exception:
        # Never echo executable paths, temporary directories or child output.
        raise SystemExit("idle benchmark failed") from None
