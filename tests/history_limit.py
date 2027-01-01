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

    # The registry may have changed or disappeared. Match the exact saved
    # account first, then select the newest matching jobs in their current state.
    def save(n, account, status, code, time, provider="gemini", **extra):
        directory = jobs / f"{n:016x}"
        directory.mkdir(mode=0o777 if os.name == "nt" else 0o700)
        row = dict(id=directory.name, provider=provider, state=status, exit=code, account=account,
                   created_ms=time, remote_id=remote_id, message="history-canary", **extra)
        (directory / "meta.json").write_bytes(json.dumps(row).encode())
        return row

    older = save(201, "build", "unknown", None, 201)
    newer = save(202, "build", "unknown", None, 201)
    fail = save(203, "build", "failed", 23, 202, stdout_dropped=32, stderr_dropped=0)
    save(204, "build-east", "unknown", None, 204)
    save(205, "Build", "unknown", None, 205)
    result = listing("--limit", "1", "--state", "unknown", "--json", "--account", "build")
    assert result.returncode == 0 and json.loads(result.stdout) == [newer], result
    assert json.loads(listing("--account", "build", "--json").stdout) == [fail, newer, older]
    assert listing("--account", "absent", "--brief").stdout == b""
    assert listing("--account", "absent", "--json").stdout == b"[]\n"
    assert listing("--state", "unknown", "--account", "build", "--limit", "1").stdout == (
        f"{newer['id']}\tgemini\tunknown\tnull\t{remote_id}\n".encode())
    lines = [f"{fail['id']}\tfailed\t23\t32\t0\n",
             f"{newer['id']}\tunknown\t-\n", f"{older['id']}\tunknown\t-\n"]
    for limit in (None, 1, 2, 3):
        options = ("--limit", str(limit)) if limit else ()
        p = listing("--brief", "--account", "build", *options)
        assert p.returncode == 0 and not p.stderr and p.stdout == "".join(lines[:limit]).encode()
    args = ("--state", "failed", "--brief")
    assert listing(*args, "--limit", "1").stdout == lines[0].encode()
    for flags in (("--provider",), ("--provider", ""), ("--provider", "invalid"),
                  ("--provider", "gemini", "--provider", "local"),
                  ("--brief", "--json"), ("--account",), ("--state",), ("--account", "../bad"),
                  ("--account", "build", "--account", "other"), ("--state", "err"),
                  ("--state", "queued", "--state", "unknown"), ("--brief", "--brief"),
                  ("--limit", "2", "--limit", "1"), ("--truncated", "--truncated")):
        p = listing(*flags)
        assert p.returncode == 125 and not p.stdout and p.stderr, flags

    # Legacy jobs can omit a null exit. Don't let a listing of a
    # different state remove a completed job's pending staging files.
    legacy = save(207, "archive", "unknown", None, 206)
    del legacy["exit"]
    (jobs / legacy["id"] / "meta.json").write_text(json.dumps(legacy), encoding="utf-8")
    assert listing("--account", "archive", "--brief").stdout == f"{legacy['id']}\tunknown\t-\n".encode()
    pending = save(208, "archive", "done", 0, 209, input_cleanup_pending=True)
    staged = jobs / pending["id"] / "stdin"
    staged.write_bytes(b"never read")
    archived = listing("--state", "unknown", "--account", "archive", "--json")
    assert json.loads(archived.stdout) == [legacy] and staged.exists()

    # A successful exit can still have incomplete output. Filter before
    # limiting, and skip unrelated cleanup for jobs without recorded drops.
    cut = save(211, "build-alt", "done", 0, 211, provider="codex", stderr_dropped=4)
    save(212, "build-alt", "done", 0, 212, stdout_dropped=0, stderr_dropped=0)
    save(213, "build-alt", "done", 0, 213, logs_pruned=True)
    for offset, value in enumerate((-1, "2", True, 0.5, None)):
        save(220 + offset, "invalid", "done", 0, 220 + offset, stdout_dropped=value)
    assert json.loads(listing("--truncated", "--json").stdout) == [cut, fail]
    assert staged.exists()
    assert listing("--truncated", "--state", "failed", "--brief").stdout == lines[0].encode()
    assert listing("--state", "done", "--limit", "1", "--truncated", "--brief").stdout == (
        f"{cut['id']}\tdone\t0\t0\t4\n".encode())
    assert json.loads(listing("--account", "build", "--truncated", "--json").stdout) == [fail]
    assert listing("--truncated", "--provider", "gemini", "--state", "done", "--brief").stdout == b""
    assert json.loads(listing("--limit", "1", "--truncated", "--provider", "codex", "--json").stdout) == [cut]
    health = subprocess.check_output([binary, "health", "--since", "4294967295", "--json"],
                                     cwd=tmp, env=env, timeout=10)
    assert json.loads(health)["overall"]["truncated"] == 2

    # A dead worker becomes unconfirmed when inspected. A filter for a
    # different account must leave the worker and its staged input untouched.
    vanished = save(206, "elsewhere", "submitting", None, 210)
    folder = jobs / vanished["id"]
    (folder / "worker.lock").touch()
    (folder / "stdin").write_bytes(b"history-canary")
    original = (folder / "meta.json").read_bytes()
    other = save(209, "Build", "unknown", None, 220, provider="codex-agent")
    assert json.loads(listing("--provider", "codex-agent", "--json").stdout) == [other]
    assert listing("--account", "Build", "--provider", "codex", "--brief").stdout == b""
    assert listing("--provider", "codex-agent", "--limit", "1", "--state", "unknown",
                   "--brief").stdout == f"{other['id']}\tunknown\t-\n".encode()
    assert (folder / "meta.json").read_bytes() == original and (folder / "stdin").exists()
    both = listing("--provider", "gemini", "--account", "build", "--state", "unknown",
                   "--limit", "1", "--json")
    assert json.loads(both.stdout) == [newer]
    assert json.loads(listing("--account", "build", "--json").stdout) == [fail, newer, older]
    assert (folder / "meta.json").read_bytes() == original and (folder / "stdin").exists()
    result = listing("--account", "elsewhere", "--state", "unknown", "--brief")
    assert result.returncode == 0 and result.stdout == f"{vanished['id']}\tunknown\t-\n".encode(), result
    assert json.loads(listing("--account", "elsewhere", "--state", "submitting", "--json").stdout) == []
