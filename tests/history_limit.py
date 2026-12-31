"""Check bounded history selection against synthetic local metadata."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


binary = Path(sys.argv[1]).resolve()

with tempfile.TemporaryDirectory() as tmp:
    state = Path(tmp) / "state"
    env = dict(os.environ, HOME=tmp, STRATO_STATE=str(state))

    def listing(*args):
        return subprocess.run([binary, "list", *args], cwd=tmp, env=env, timeout=10,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True)

    for args in [(), ("0",), ("-1",), ("2x",), ("100001",), ("4294967297",)]:
        result = listing("--limit", *args)
        assert result.returncode != 0 and not result.stdout, result

    # Let the CLI create the private state and jobs directories, including Windows ACLs.
    empty = listing("--limit", "1", "--json")
    assert empty.returncode == 0 and json.loads(empty.stdout) == [], empty

    # Newest first. Limits 2 and 3 split the tie. Incomplete timestamps rank as zero.
    fixtures = [(2, 2**64 - 1), (13, 101), (9, 101), (1, 101), (15, 100),
                (12, None), (7, 0), (6, -1), (4, "999")]
    expected = [dict(id=f"{n:016x}", created_ms=stamp, provider="local",
                     state="done", exit=0, usage={"input_tokens": n}) for n, stamp in fixtures]
    jobs = state / "jobs"
    for row in reversed(expected):
        directory = jobs / row["id"]
        directory.mkdir(mode=0o777 if os.name == "nt" else 0o700)
        (directory / "meta.json").write_text(json.dumps(row), encoding="utf-8")
    # An incomplete job must not consume a slot.
    (jobs / "ffffffffffffffff").mkdir(mode=0o777 if os.name == "nt" else 0o700)

    for limit in (1, 2, 3, 5, len(expected), 100000):
        result = listing("--json", "--limit", str(limit))
        assert result.returncode == 0 and json.loads(result.stdout) == expected[:limit], result

    text = listing("--limit", "2")
    assert text.returncode == 0, text
    assert [line.split()[0] for line in text.stdout.splitlines()] == [r["id"] for r in expected[:2]], text
