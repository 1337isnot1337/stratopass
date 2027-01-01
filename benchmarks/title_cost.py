"""Time agy's actual title command offline, including its shell and stdin pipe."""

import json
from pathlib import Path
import resource
import shlex
from statistics import median
import subprocess
import sys
import tempfile
import time


SESSION = "9dc0cb2b-1787-43fb-a317-c5b751867d3b"


def callback(binary, root, env):
    # Stop at terminal creation, before any of the command can be pasted.
    for tool, script in (("agy", 'test "$1" = --version && echo 1.6.7'),
                         ("tmux", 'shift 5\nif test "$1" = new-session; then\n'
                                  '  printf %s "$9" > "$HOME/settings"\nfi\nexit 1')):
        target = root / tool
        target.write_text("#!/bin/sh\n" + script + "\n")
        target.chmod(0o700)
    (root / "python3").symlink_to(sys.executable)
    result = subprocess.run([binary, "run", "--provider", "gemini", "-w", SESSION, "--json", "--", "true"],
                            cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
    assert result.returncode == 125 and json.loads(result.stdout)["state"] == "blocked"
    title = json.loads((root / "settings").read_text())["title"]
    assert title["enabled"] and title["type"] == "command"
    return title["command"]


def cpu():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def measure(binary):
    with tempfile.TemporaryDirectory(prefix="title cost ") as tmp:
        root = Path(tmp)
        env = dict(HOME=tmp, STRATO_STATE=str(root / "state"), PATH=tmp)
        command = callback(binary, root, env)
        args = shlex.split(command)
        native = args[:3] == ["exec", str(binary), "--gemini-title"]
        if native:
            env["PATH"] = str(root / "empty")
        inputs = [(json.dumps(dict(conversation_id=SESSION, agent_state="idle", pending_input_count=n,
                                   email="private")).encode(), n) for n in (0, 1)]

        def update(payload, pending):
            p = subprocess.run(["/bin/sh", "-c", command], cwd=root, env=env, input=payload,
                               capture_output=True, check=True, timeout=3)
            assert not p.stderr and b"private" not in p.stdout
            if pending:
                assert p.stdout.split()[0:2] == [b"stratopass", b"busy"]
            else:
                assert p.stdout.strip() == f"stratopass idle {SESSION}".encode()

        update(*inputs[0])  # Warm the file cache.
        wall, cost = [], []
        samples = inputs * 4
        for _ in range(5):
            start, start_cpu = time.perf_counter(), cpu()
            for payload, pending in samples:
                update(payload, pending)
            cost.append((cpu() - start_cpu) * 1000 / len(samples))
            wall.append((time.perf_counter() - start) * 1000 / len(samples))
        return dict(native=native, updates=len(samples) * len(cost),
                    cpu_ms=round(median(cost), 3), wall_ms=round(median(wall), 3))


if __name__ == "__main__":
    old, new = (measure(Path(s).resolve(strict=True)) for s in sys.argv[1:])
    assert not old["native"] and new["native"]
    print(json.dumps(dict(v0314=old, candidate=new), separators=(",", ":")))
