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
                              stdin=subprocess.DEVNULL, capture_output=True)

    for args in [(), ("0",), ("-1",), ("2x",), ("100001",), ("4294967297",)]:
        result = listing("--limit", *args)
        assert result.returncode != 0 and not result.stdout, result

    # Let the CLI create the private state and jobs directories, including Windows ACLs.
    empty = listing("--limit", "1", "--json")
    assert empty.returncode == 0 and json.loads(empty.stdout) == [], empty
    for mode, expected_bytes in (((), b""), (("--json",), b"[]\n")):
        result = listing(*mode)
        assert result.returncode == 0 and result.stdout == expected_bytes and not result.stderr, result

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

    # Ties and invalid timestamps must sort identically with and without
    # a limit, including when the cutoff falls in the middle of a tie.
    for mode in ((), ("--json",)):
        full = listing(*mode)
        bounded = listing(*mode, "--limit", str(len(expected)))
        assert full.returncode == bounded.returncode == 0 and full.stdout == bounded.stdout
        if mode:
            assert json.loads(full.stdout) == expected
        else:
            assert [line.split()[0] for line in full.stdout.decode().splitlines()] == [
                row["id"] for row in expected]

    text = listing("--limit", "2")
    assert text.returncode == 0, text
    ids = [line.split()[0] for line in text.stdout.decode().splitlines()]
    assert ids == [r["id"] for r in expected[:2]], text

    # Unique timestamps give both list paths the same order. Each large row fits
    # the metadata cap, but the newest two together exceed 64 KiB.
    remote_id = "build.01:" + "ab" * 16
    expected[0].update(provider="dock", state="failed", exit=17, remote_id=remote_id)
    expected[1].update(provider="ssh", state="unknown", exit=None)
    for i, row in enumerate(expected):
        row["created_ms"] = len(expected) - i
        if i < 2:
            row["message"] = "history-canary " + 'remote "雪" \\ 🧭 ' * 2048
        (jobs / row["id"] / "meta.json").write_bytes(json.dumps(row, ensure_ascii=False).encode())

    # A failed parse or an oversized file must not contaminate subsequent reads.
    for n in (100, 101):
        directory = jobs / f"{n:016x}"
        directory.mkdir(mode=0o777 if os.name == "nt" else 0o700)
        data = json.dumps(dict(expected[0], id=directory.name), ensure_ascii=False).encode()
        (directory / "meta.json").write_bytes(data + b"!" if n == 100 else data.ljust(65537))

    for args in (["stats"], ["health", "--since", "4294967295"]):
        raw = subprocess.check_output([binary, *args, "--json"], cwd=tmp, env=env, timeout=10)
        assert json.loads(raw)["overall"]["jobs"] == len(expected) and b"history-canary" not in raw, args

    summaries = [f'{expected[0]["id"]}\tdock\tfailed\t17\t{remote_id}\n',
                 f'{expected[1]["id"]}\tssh\tunknown\tnull\n']
    summaries.extend(f'{row["id"]}\tlocal\tdone\t0\n' for row in expected[2:])
    for limit in (None, len(expected), 2):
        args = () if limit is None else ("--limit", str(limit))
        text = listing(*args)
        assert text.returncode == 0 and not text.stderr, text
        assert text.stdout == "".join(summaries[:limit]).encode(), args

        result = listing(*args, "--json")
        assert result.returncode == 0, result.stderr
        payload = json.dumps(expected[:limit], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        assert result.stdout == payload.encode() + b"\n", args
