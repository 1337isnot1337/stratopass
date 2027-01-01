"""Linux offline comparison: python3 -I benchmarks/codex_receipt.py BASELINE CANDIDATE.

The stand-in emits one pure legacy receipt with two 1 MiB binary tails. The
existing wait4 harness checks both streams and exit 23, measuring total CPU
and the largest single-process peak RSS through exit, including the stand-in.
Fixture generation is outside the measurement. Discard one warmup per build.
"""
from base64 import b64encode
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from workloads import SAMPLES, measure, summarize


def sample(binary):
    out = bytes(range(256)) * 4096
    err = out[::-1]
    receipt = dict(job="JOB-ID", exit=23)
    for name, data in (("stdout", out), ("stderr", err)):
        receipt[name] = b64encode(data).decode("ascii")
        receipt[name + "_sha256"] = sha256(data).hexdigest()
        receipt[name + "_dropped"] = 0
    events = [dict(type="thread.started", thread_id="019abcde-1234-7123-8123-123456789abc"),
              dict(type="turn.started"),
              dict(type="item.completed", item=dict(type="agent_message", phase="final_answer",
                                                    text=json.dumps(receipt))),
              dict(type="turn.completed")]
    before, after = "".join(json.dumps(event) + "\n" for event in events).split("JOB-ID")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        (root / "before").write_text(before)
        (root / "after").write_text(after)
        tool = root / "codex"
        tool.write_text("""#!/bin/sh
set -eu
/bin/cat >/dev/null
set -- "$STRATO_STATE"/jobs/*
/bin/cat "$HOME/before"
printf %s "${1##*/}"
exec /bin/cat "$HOME/after"
""")
        tool.chmod(0o700)
        env = dict(HOME=str(root), PATH=str(root), STRATO_STATE=str(root / "state"))
        args = ["run", "--provider", "codex-agent", "--tail", str(len(out)), "--", "probe"]
        return [measure(binary, env, args, 23, out, err)], {"bytes_per_tail": len(out)}


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.platform != "linux":
        raise SystemExit("Linux usage: codex_receipt.py BASELINE CANDIDATE")
    try:
        paths = [Path(arg).resolve(strict=True) for arg in sys.argv[1:]]
        if paths[0].samefile(paths[1]):
            raise SystemExit("Use distinct baseline and candidate builds")
        rows = [[], []]
        for trial in range(SAMPLES + 1):
            for i in (0, 1) if trial % 2 else (1, 0):
                result = sample(str(paths[i]))
                if trial:
                    rows[i].append(result)
        print(json.dumps(dict(samples=SAMPLES, baseline=summarize(rows[0]), candidate=summarize(rows[1]))))
    except Exception:
        raise SystemExit("Codex receipt benchmark failed") from None
