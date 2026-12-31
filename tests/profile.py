"""Exercise profile loading through the offline CLI."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


cli = Path(sys.argv[1]).resolve()
name = "build_1.us-east"
base = {"provider": "dock", "workspace": "builder"}


def check(expected=None, *, profile=name, provider="dock", mode="direct", tail=4096):
    result = subprocess.run(
        [cli, "run", "--profile", profile, "--dry-run", "--json", "--", "foo"],
        env=env, cwd=root, text=True, capture_output=True, timeout=5,
    )
    if expected is None:
        assert result.returncode > 0, result
    else:
        assert result.returncode == 0, result
        job = json.loads(result.stdout)
        assert (job["provider"], job["workspace"]) == (provider, expected), job
        assert (job["mode"], job["tail"]) == (mode, tail), job


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    path.chmod(0o600)


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    config = root / "custom.json"
    xdg = root / "xdg"
    env = dict(os.environ, HOME=tmp, XDG_CONFIG_HOME=str(xdg), STRATO_CONFIG=str(config),
               STRATO_STATE=str(root / "state"))
    write(root / ".config/stratopass/config.json", {"profiles": {name: dict(base, workspace="home")}})
    write(xdg / "stratopass/config.json", {"profiles": {name: dict(base, workspace="xdg")}})
    check()  # A missing explicit config must not silently select another workspace.
    valid = json.dumps({"profiles": {name: base}})
    for text in ['{"profiles":', valid + "\0extra", valid + " " * 1048576,
                 valid.replace('"provider":', '"provider": "local", "provider":')]:
        config.write_text(text, encoding="utf-8")
        config.chmod(0o600)
        check()
    for data in [[], {}, {"profiles": []}, {"profiles": {name: base}, "extra": True},
                 {"profiles": {name: base, "other": dict(base, typo="oops")}}]:
        write(config, data)
        check()
    for bad in [
        None, [], {}, {"workspace": "builder"}, dict(base, provider="local"),
        {"provider": "codex"}, {"provider": "colab-ssh"}, dict(base, provider="codex-agent"),
        dict(base, provider="unknown"), dict(base, provider=3), dict(base, script="echo"),
        dict(base, workspace=False), dict(base, bin=[]), dict(base, cwd=None),
        dict(base, env="test"), dict(base, bin="tool\0extra"),
        *(dict(base, timeout=t) for t in [0, 86401, 1.5, "30", True, 2**32 + 1]),
        *(dict(base, tail=t) for t in [-1, 1048577, False, 2**64 - 1]),
    ]:
        write(config, {"profiles": {name: bad}})
        check()
    for bad_name in ["../build", "two words", "x" * 65]:
        write(config, {"profiles": {bad_name: base}})
        check(profile=bad_name)

    write(config, {"profiles": {name: base}})
    check(profile="missing")
    for mode in (0o620, 0o602):
        config.chmod(mode)
        check()
    config.chmod(0o600)
    link = root / "link"
    link.symlink_to(config)
    env["STRATO_CONFIG"] = str(link)
    check()
    env["STRATO_CONFIG"] = str(config)
    for timeout, tail in [(1, 0), (86400, 1048576)]:
        full = dict(base, bin="dock", cwd="/tmp", timeout=timeout, tail=tail)
        write(config, {"profiles": {"other": dict(base, workspace="other"), name: full}})
        check("builder", tail=tail)
    write(config, {"profiles": {
        "direct": {"provider": "codex", "workspace": "cloud-1"},
        "agent": {"provider": "codex-agent"},
        "quiet": {"provider": "codex-agent", "tail": 0},
        "notebook": {"provider": "colab-ssh", "workspace": "bench-1"},
    }})
    check("cloud-1", profile="direct", provider="codex")
    check("", profile="agent", provider="codex-agent", mode="agent", tail=512)
    check("", profile="quiet", provider="codex-agent", mode="agent", tail=0)
    check("bench-1", profile="notebook", provider="colab-ssh")
    del env["STRATO_CONFIG"]
    check("xdg")
    env["XDG_CONFIG_HOME"] = "xdg"
    check("home")
    del env["XDG_CONFIG_HOME"]
    check("home")

    # A program exiting 125 and a disconnected SSH transport both return 125
    # from the CLI. Only the former has a confirmed program exit.
    ssh = root / "profile ssh"
    ssh.write_text('#!/bin/sh\nprintf saved\nprintf diagnostic >&2\nexit "$SSH_EXIT"\n')
    ssh.chmod(0o700)
    env.update(PATH=tmp, STRATO_CONFIG=str(config))
    write(config, {"profiles": {name: dict(provider="ssh", workspace="build", bin=str(ssh))}})

    def invoke(*args, code=125):
        result = subprocess.run([cli, *args], env=env, cwd=root, capture_output=True, timeout=5)
        assert result.returncode == code, result
        return result.stdout, result.stderr

    for ssh_exit, state, code in [(125, "failed", 125), (255, "unknown", None)]:
        env["SSH_EXIT"] = str(ssh_exit)
        out, err = invoke("run", "--profile", name, "--json", "--", "true")
        assert err == b"", err
        job = json.loads(out)
        assert (job["state"], job["exit"]) == (state, code), job
        job_id = job["id"]
        out, err = invoke("result", job_id, "--json")
        assert not err and json.loads(out) == job, (out, err)
        logs = invoke("logs", job_id, code=0)
        assert logs == (b"saved", b"diagnostic"), logs
        replay = invoke("result", job_id)
        if code is None:
            assert not replay[0] and b"unknown" in replay[1], replay
        else:
            assert replay == logs, replay
