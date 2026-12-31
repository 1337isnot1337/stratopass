"""Exercise the SSH CLI through a local stand-in for the remote login shell."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


cli = Path(sys.argv[1]).resolve()
gnu_timeout = shutil.which("timeout")
if not gnu_timeout:
    sys.exit("GNU timeout is required on PATH")
fake = r'''#!/bin/sh
set -eu
: > "$HOME/called"
while [ "$#" -gt 0 ] && [ "$1" != -- ]; do
    printf '%s\n' "$1" >> "$HOME/options"
    shift
done
[ "$#" -eq 3 ] && [ "$2" = build ] || exit 90
if [ -n "$DISCONNECT" ]; then
    echo 'connection lost' >&2
    exit "$DISCONNECT"
fi
cd "$HOME/remote"
export PATH="$HOME/remote:/usr/bin:/bin"
exec /bin/sh -c "$3"
'''


def check_profile(root):
    # -G only evaluates the supplied config. No user ssh config or connection.
    opts = (root / "options").read_text().splitlines()
    assert "RemoteCommand=none" in opts and "SessionType=default" in opts, opts
    ssh = shutil.which("ssh")
    if not ssh:
        return
    config = root / "config"
    config.write_text("""Host build
    User workspace
    IdentityFile /nonexistent/test
    HostKeyAlias generated-host
    KnownHostsCommand false sshkey %h
    ProxyCommand false tunnel %h %p
    RequestTTY force
    RemoteCommand cd /repo && exec /bin/sh
    SessionType none
""")
    dry = subprocess.run([ssh, "-G", "-F", config, *opts, "--", "build", "true"],
                         capture_output=True, text=True, check=True, timeout=5)
    settings = dry.stdout.splitlines()
    for line in ("user workspace", "identityfile /nonexistent/test", "hostkeyalias generated-host",
                 "knownhostscommand false sshkey %h", "proxycommand false tunnel %h %p",
                 "sessiontype default"):
        assert line in settings, line


def check(argv, *, host="build", script=None, cwd=None, code=0, disconnect=None, profile=False,
          stdout=b"", stderr=b""):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        store = root / "state"
        remote = root / "remote"
        remote.mkdir()
        (remote / "timeout").symlink_to(Path(gnu_timeout).absolute())
        ssh = root / "ssh"
        ssh.write_text(fake)
        ssh.chmod(0o700)
        # Only the stand-in is reachable on the client's PATH.
        env = dict(HOME=tmp, PATH=tmp, STRATO_STATE=str(store),
                   DISCONNECT=str(disconnect) if disconnect else "")
        args = [cli, "run", "--provider", "ssh", "-w", host]
        if script is not None:
            (root / "local script").write_text(script)
            args.extend(["--script", "local script"])
        if cwd is not None:
            (remote / cwd).mkdir()
            args.extend(["--cwd", cwd])

        result = subprocess.run([*args, "--", *argv], cwd=root, env=env,
                                capture_output=True, timeout=10)
        assert not list(root.rglob("injected")), result
        if host != "build":
            assert result.returncode != 0 and not (root / "called").exists(), result
            return
        assert (root / "called").exists(), result
        if profile:
            check_profile(root)
        if disconnect:
            assert result.returncode != 0, result
        else:
            assert result.returncode == code, result
        listing = subprocess.run([cli, "list", "--json"], cwd=root, env=env,
                                 capture_output=True, check=True, timeout=5)
        [job] = json.loads(listing.stdout)
        state = "unknown" if disconnect else "failed" if code else "done"
        assert job["state"] == state, job
        [out] = store.rglob("stdout")
        assert out.read_bytes() == stdout, result
        assert out.with_name("stderr").read_bytes() == stderr, result


check(["true"], host="-oProxyCommand=touch injected")
args = ["", "two words", "a'b", "a\nb", r"two\\slashes", "$HOME", "*", "--provider",
        "$(touch injected)", "'; touch injected; #"]
expected = b"".join(arg.encode() + b"\0" for arg in args)
check(["printf", r"%s\0", *args], stdout=expected, profile=True)

directory = "-build ' $(touch injected)"
check(args, script=r'''
printf '%s\0' "$0" "$@"
printf '%s' "${PWD##*/}" >&2
''', cwd=directory, stdout=b"/bin/sh\0" + expected, stderr=directory.encode())

check(["/bin/sh", "-c", "exit 17"], code=17)
for code in (254, 255):
    # User bytes resembling the wrapper's status record must survive verbatim.
    check(["/bin/sh", "-c", rf"printf 'x\000stratopass-status=255' >&2; exit {code}"],
          code=code, stderr=b"x\0stratopass-status=255")
    check(["true"], disconnect=code, stderr=b"connection lost\n")

check(["/bin/sh","-c","printf before >&2; kill -TERM $$"], code=143, stderr=b"before")
