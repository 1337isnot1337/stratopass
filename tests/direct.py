"""The default Codex path only contacts SSH, even when a provider fails."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


cli = Path(sys.argv[1]).resolve()
gnu_timeout = shutil.which("timeout")
if not gnu_timeout:
    sys.exit("GNU timeout is required on PATH")
alias = "codex-build"
ssh = r'''#!/bin/sh
set -eu
while [ "$#" -gt 0 ] && [ "$1" != -- ]; do shift; done
[ "$#" -eq 3 ] && [ "$2" = codex-build ] || exit 91
printf '%s\n' "$2" >> "$HOME/connections"
if [ "$CASE" = disconnect ]; then exit 255; fi
export VIA_SSH=yes
exec /bin/sh -c "$3"
'''
trap = r'''#!/bin/sh
printf '%s\n' "$0" >> "$HOME/forbidden"
exit 127
'''
program = r'''
printf '%s\n' "$VIA_SSH" >> "$HOME/executions"
printf '%s' "$1"
exit "$2"
'''


def check(case, state, code=None, *, explicit=False):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        env = dict(PATH=tmp, HOME=tmp, STRATO_STATE=str(root / "state"), CASE=case)

        def install(name, script):
            (root / name).write_text(script)
            (root / name).chmod(0o700)

        def invoke(*args):
            return subprocess.run([cli, *args], env=env, cwd=root, timeout=8, capture_output=True)

        # The isolated PATH contains no real providers. Trap any fallback, even
        # if an unavailable model client would normally just return exit 127.
        (root / "timeout").symlink_to(Path(gnu_timeout).absolute())
        if case != "missing-ssh":
            install("ssh", ssh)
        if case != "missing-agents":
            for name in ("codex", "codex-agent", "claude", "gemini", "agy", "dock", "raft", "colab"):
                install(name, trap)
        options = ["--provider", "codex"] if explicit else []
        if case != "missing-alias":
            options += ["-w", alias]
        literal = "$(codex exec --cloud) --provider codex-agent"
        result = invoke("run", *options, "--", "/bin/sh", "-c", program, "test", literal, str(code or 0))
        jobs = json.loads(invoke("list", "--json").stdout)
        assert not (root / "forbidden").exists(), case
        connections = root / "connections"
        if case in ("missing-ssh", "missing-alias"):
            assert not connections.exists(), case
        else:
            assert connections.read_text().splitlines() == [alias], case
        if code is None:
            assert result.returncode != 0 and not (root / "executions").exists(), result
        else:
            assert result.returncode == code and result.stdout == literal.encode(), result
            assert (root / "executions").read_text().splitlines() == ["yes"], case
        if case == "missing-alias":
            assert not jobs, jobs
            return
        [job] = jobs
        assert (job["provider"], job["mode"], job["workspace"]) == ("codex", "direct", alias), job
        assert (job["state"], job["exit"]) == (state, code), job


check("missing-agents", "done", 0)
check("success", "done", 0)
check("command-error", "failed", 7)
check("explicit", "done", 0, explicit=True)
check("disconnect", "unknown")
check("missing-ssh", "blocked")
check("missing-alias", None)
