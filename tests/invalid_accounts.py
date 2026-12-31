"""Offline POSIX checks for rejected account additions and safe retries."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile


cli = Path(sys.argv[1]).resolve()


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    home = root / "home"
    home.mkdir(mode=0o700)
    config = home / "accounts.json"
    env = dict(HOME=str(home), PATH=str(home), STRATO_STATE=str(home / "state"),
               STRATO_ACCOUNTS=str(config))
    first, second, unused = home / "first", home / "second", home / "unused"
    for tool in (first, second, unused):
        tool.write_text('#!/bin/sh\n: > "$HOME/executed"\nexit 1\n')
        tool.chmod(0o700)

    def add(*args, code=125):
        result = subprocess.run([cli, "accounts", "add", *args], env=env, cwd=home,
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
        assert result.returncode == code, result
        assert not (home / "executed").exists(), result

    original = ["--provider", "codex-agent", "--bin", first]
    replacement = ["--provider", "codex-agent", "--bin", second]
    add("saved", *original, code=0)
    saved = config.read_bytes()
    assert isinstance(json.loads(saved), dict)

    for name in ("", ".", "..", "../escape", "dir/name", r"..\escape", str(root / "escape"),
                 "--help", "two words", "line\nbreak", "bad;exit"):
        add(name, *replacement)
        assert config.read_bytes() == saved and not (root / "escape").exists(), name

    for args in [
        ["saved", *replacement],
        ["new", "--provider", "local", "--bin", second],
        ["new", "--provider", "unknown", "--bin", second],
        ["new", *replacement, "-w", "builder"],
        ["new", *replacement, "--provider", "codex-agent"],
        ["new", *replacement, "--bin", unused],
        ["new", "--provider", "codex-agent", "--bin"],
    ]:
        add(*args)
        assert config.read_bytes() == saved, args

    # A symlink must neither redirect a write nor be replaced by a rename.
    for target in (config, home / "missing"):
        link = home / (target.name + ".link")
        link.symlink_to(target)
        env["STRATO_ACCOUNTS"] = str(link)
        add("new", *replacement)
        assert link.is_symlink() and link.resolve() == target.resolve()
        assert config.read_bytes() == saved and not (home / "missing").exists()
    env["STRATO_ACCOUNTS"] = str(config)

    # Failed retries must preserve the exact damaged bytes until repaired.
    for damaged in (b"", b"[]", saved.rstrip()[:-1], saved + b"\0trailing"):
        config.write_bytes(damaged)
        for _ in range(2):
            add("new", *replacement)
            assert config.read_bytes() == damaged
    config.write_bytes(saved)
    add("new", *replacement, code=0)
    updated = config.read_bytes()
    assert isinstance(json.loads(updated), dict) and updated != saved
    # An unused executable isolates duplicate names from duplicate paths.
    for name in ("saved", "new"):
        add(name, "--provider", "codex-agent", "--bin", unused)
        assert config.read_bytes() == updated, name
