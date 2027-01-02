"""Offline validation and dry-run checks for run and submit."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile


cli = Path(sys.argv[1]).resolve()


def invoke(*args, data=b""):
    result = subprocess.run([cli, *args], cwd=root, env=env, input=data, capture_output=True, timeout=5)
    assert not marker.exists(), result
    return result


def reject(*args, data=b""):
    result = invoke(*args, data=data)
    assert result.returncode == 125 and not result.stdout and result.stderr, result


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    config = root / "config.json"
    config.write_text(json.dumps({"profiles": {"build": {"provider": "dock", "workspace": "ci"}}}))
    config.chmod(0o600)
    env = dict(HOME=tmp, PATH=tmp, STRATO_STATE=str(root / "state"), STRATO_CONFIG=str(config))
    marker = root / "ran"
    # Catch both provider probes and execution of the requested program.
    program = root / "program"
    for executable in (root / "ssh", root / "codex", root / "dock", root / "python3", program):
        executable.write_text('#!/bin/sh\n: > "$HOME/ran"\nexit 97\n')
        executable.chmod(0o700)

    workspace = ["-w", "builder"]
    profile = ["--profile", "build"]
    command = ["--", str(program)]
    script = root / "my script.py"
    (root / "link.py").symlink_to(script.name)
    (root / "-").write_bytes(b"")
    invalid = [
        command,  # Default Codex still requires an explicit workspace.
        ["--provider", "codex-agent", *workspace, *command],
        ["--provider", "grok", *workspace, *command],
        ["--provider", "dock", *command],
        ["-w", "", *command],
        ["--provider", "unknown", *workspace, *command],
        ["--provider", "", *workspace, *command],
        [*workspace, "--bogus", *command],
        [*workspace, "-1", *command],
        [*workspace, str(program)],  # Missing separator.
        workspace,
        [*workspace, "--"],
        [*workspace, "--", "", "arg"],
        [*profile, "--"],
        ["--provider", "local", "--"],
    ]
    for option in ("--provider", "--profile", "-w", "--timeout", "--tail", "--python"):
        args = [option] if option == "-w" else [*workspace, option]
        invalid.extend([args, [*args, *command]])

    malformed = ["", "-1", "+1", " 1", "1 ", "1s", "1.5", "4294967297", "18446744073709551616"]
    for option, outside in [("--timeout", ["0", "86401"]), ("--tail", ["-0", "1048577"])]:
        invalid.extend([*workspace, option, value, *command] for value in malformed + outside)

    for action in ("run", "submit"):
        # POSIX argv can contain invalid UTF-8. Reject it before dispatch, even without --dry-run.
        result = invoke(action, "--provider", "codex-agent", *command, b"private-arg\xff")
        assert result.returncode == 125 and b"UTF-8" in result.stderr, result
        assert not result.stdout and b"private-arg" not in result.stderr, result

        prefix = [action, "--dry-run", "--json"]
        for args in invalid:
            result = invoke(*prefix, *args)
            assert result.returncode > 0, result

        # These would change the plan or fail validation before the separator.
        literal = ["--json", '{"provider":"local"}', "--profile", "missing", "--provider",
                   "local", "-w", "other", "--timeout", "0", "--tail", "-1", "--bogus",
                   "--python", "missing.py", "--script", "-", "--", "", "two words"]

        script.write_bytes(b"# valid for both interpreters\n")
        for flags in ([action], prefix):
            for first, second in [("--python", "--script"), ("--script", "--python")]:
                reject(*flags, *workspace, first, script.name, second, script.name)

        python = [*prefix, *workspace, "--python"]
        reject(*python, script.name, "--python", script.name)
        for path in ("", "missing.py", ".", "link.py"):
            reject(*python, path, data=b"pass\n")

        # An empty file is valid. Only a bare "-" reads stdin, which cannot be empty.
        result = invoke(*python, "./-", data=b"\0")
        assert result.returncode == 0 and json.loads(result.stdout)["python_script"] is True, result
        reject(*python, "-")
        nul = b"pass\n\0tail"
        script.write_bytes(nul)
        reject(*python, script.name)
        reject(*python, "-", data=nul)

        for target, limit in [(workspace, 1024 * 1024), (profile, 96 * 1024)]:
            options = [*prefix, *target, "--python"]
            body = b"#" * limit
            script.write_bytes(body)
            for path, data in [(script.name, b""), ("-", body)]:
                result = invoke(*options, path, "--", *literal, data=data)
                assert result.returncode == 0, result
                plan = json.loads(result.stdout)
                assert plan["script"] is True and plan["python_script"] is True, plan
                assert plan["state"] == "planned" and plan["argc"] == len(literal), plan
            script.write_bytes(body + b"#")
            reject(*options, script.name)
            reject(*options, "-", data=body + b"#")

        for options, expected in [
            ([*workspace, "--timeout", "1", "--tail", "0"], ("codex", "direct", "builder")),
            (["--provider", "dock", *workspace, "--timeout", "86400", "--tail", "1048576"],
             ("dock", "direct", "builder")),
            (profile, ("dock", "direct", "ci")),
            (["--provider", "codex-agent"], ("codex-agent", "agent", "")),
            (["--provider", "grok"], ("grok", "agent", "")),
            (["--provider", "local"], ("local", "local", "")),
        ]:
            result = invoke(*prefix, *options, *command, *literal)
            assert result.returncode == 0, result
            plan = json.loads(result.stdout)
            assert (plan["provider"], plan["mode"], plan["workspace"]) == expected, plan
            assert plan["script"] is False and not plan.get("python_script"), plan
            assert plan["argc"] == 1 + len(literal), plan

        listing = invoke("list", "--json")
        assert listing.returncode == 0 and json.loads(listing.stdout) == [], listing
