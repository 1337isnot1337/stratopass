"""Offline push/pull via an isolated fake SSH host and a real login shell."""
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile


cli = Path(sys.argv[1]).resolve()
fake = r'''
import hashlib
import os
from pathlib import Path
import subprocess
import sys

home = Path(os.environ["HOME"])
(home / "called").touch()
args = sys.argv[1:]
split = args.index("--")
assert len(args) == split + 3 and args[split + 1] == os.environ["EXPECTED_HOST"]
assert "-T" in args and args[args.index("-S") + 1] == "none"
options = [value for key, value in zip(args, args[1:split]) if key == "-o"]
for option in ("BatchMode=yes", "StrictHostKeyChecking=yes", "ForwardAgent=no",
               "ForwardX11=no", "ClearAllForwardings=yes", "RemoteCommand=none",
               "SessionType=default", "StdinNull=no", "ForkAfterAuthentication=no"):
    assert option in options, args
assert "UNTRUSTED" not in args[-1]

mode = os.environ["MODE"]
data = sys.stdin.buffer.read()
if mode == "cut-input":
    data = data[:-1]
if mode in ("extra-input", "oversize-input"):
    # The local reader already enforces the cap. Exercise the remote receiver
    # with a digest valid for either the allowed prefix or the entire overrun.
    path = data.partition(b"\0")[0]
    payload = bytes(16 * 1024 * 1024 + 1)
    checked = memoryview(payload)[:-1] if mode == "extra-input" else payload
    data = path + b"\0" + hashlib.sha256(checked).hexdigest().encode() + payload
os.environ["PATH"] = str(Path(sys.executable).parent) + ":/usr/bin:/bin"
proc = subprocess.run(["/bin/sh", "-c", args[-1]], input=data, stdout=subprocess.PIPE,
                      cwd=home / "remote")
if proc.returncode:
    (home / "called").write_text("rejected")
    sys.exit(proc.returncode)
if mode == "race":
    (home / "late").write_bytes(b"other writer")
out = proc.stdout
if mode == "short-header":
    # A 63-byte prefix of the empty file's digest must not publish an empty file.
    out = hashlib.sha256(b"").hexdigest().encode()[:-1]
if mode == "corrupt":
    out = out[:-1] + bytes([out[-1] ^ 1])
if mode == "extra":
    out += b"extra"
if mode == "overflow":
    # A truncated capture would have a valid digest and a full 16 MiB body.
    data = bytes(16 * 1024 * 1024)
    sys.stdout.buffer.write(hashlib.sha256(data).hexdigest().encode())
    sys.stdout.buffer.write(data)
    out = b"x"
sys.stdout.buffer.write(out)
sys.exit(255 if mode == "disconnect" else 0)
'''


def run(action, *args, success=False, mode="", no_ssh=False, expected_host="codex-dev_1.test"):
    marker = root / "called"
    marker.unlink(missing_ok=True)
    result = subprocess.run([cli, action, *args], cwd=root, capture_output=True, timeout=10,
                            env=dict(HOME=tmp, PATH=tmp, MODE=mode, EXPECTED_HOST=expected_host,
                                     STRATO_STATE=str(root / "state")))
    assert (result.returncode == 0) == success and result.returncode >= 0, result
    if no_ssh:
        assert not marker.exists(), result
    elif success:
        assert marker.exists(), result
        assert not result.stderr, result
    if mode.endswith("-input"):
        assert marker.read_text() == "rejected", result
    assert not list(root.rglob("injected")), result
    assert not list(root.rglob(".sf-*")), result
    return result.stdout


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp).resolve()
    remote = root / "remote"
    remote.mkdir()
    ssh = root / "ssh"
    ssh.write_text(f"#!{sys.executable}\n" + fake)
    ssh.chmod(0o700)
    host = ["-w", "codex-dev_1.test"]
    (root / "src").write_bytes(b"local")
    (remote / "src").write_bytes(b"remote")
    for action in ("push", "pull"):
        for alias in ("", "-oProxyCommand=x", ".host", "_host", "user@host", "h:p", "a b", "h;id"):
            run(action, "-w", alias, "src", "out", no_ssh=True)
        for args in (["src", "out"], [*host, "src"], [*host, "src", "out", "extra"],
                     [*host, "", "out"], [*host, "src", ""], [*host, "src", "dir/"]):
            run(action, *args, no_ssh=True)

        source, dest = (root, remote) if action == "push" else (remote, root)
        with (source / "large").open("wb") as f:
            f.truncate(16 * 1024 * 1024 + 1)
        os.mkfifo(source / "fifo")
        for bad in ("missing", ".", "large", "fifo"):
            run(action, *host, bad, "out")
            assert not (dest / "out").exists()
        (dest / "link").symlink_to("absent")
        run(action, *host, "src", "link", no_ssh=(action == "pull"))
        assert (dest / "link").is_symlink() and not (dest / "absent").exists()
        run(action, *host, "src", "src", no_ssh=(action == "pull"))
        assert (root / "src").read_bytes() == b"local"
        assert (remote / "src").read_bytes() == b"remote"

    for mode in ("cut-input", "extra-input", "oversize-input"):
        run("push", *host, "src", "out", mode=mode)
        assert not (remote / "out").exists()
    for mode in ("short-header", "corrupt", "extra", "overflow", "disconnect"):
        stdout = run("pull", *host, "src", "out", mode=mode)
        assert not stdout and not (root / "out").exists(), mode
    run("pull", *host, "src", "late", mode="race")
    assert (root / "late").read_bytes() == b"other writer"
    run("push", *host, "src", "unconfirmed", mode="corrupt")
    assert (remote / "unconfirmed").read_bytes() == b"local"

    # Distinct markers expose skipped or repeated chunks at the exact limit.
    full = bytearray(16 * 1024 * 1024)
    full[::65536] = bytes(range(256))
    full[-1] = 0xff
    for data in (b"", bytes(range(256)) * 4096, full):
        name = f"-UNTRUSTED:{len(data)} '\\\n; touch injected; # $(touch injected) *"
        (root / name).write_bytes(data)
        digest = hashlib.sha256(data).hexdigest().encode()
        assert digest in run("push", *host, name, name, success=True)
        assert (remote / name).read_bytes() == data
        assert digest in run("pull", *host, name, name + ".copy", success=True)
        assert (root / (name + ".copy")).read_bytes() == data
        for result in (remote / name, root / (name + ".copy")):
            assert result.stat().st_mode & 0o077 == 0

    # Leave no default ssh on PATH. Both aliases must use their configured executable.
    transport = ssh.rename(root / "account ssh")
    accounts = {"builder": "codex", "edge": "ssh"}
    for alias, provider in accounts.items():
        run("accounts", "add", alias, "--provider", provider, "--bin", transport,
            "-w", alias + "-host", success=True, no_ssh=True)

    for alias in accounts:
        for action, source, dest in (("push", root, remote), ("pull", remote, root)):
            name = f"{alias} {action}"
            data = name.encode() + b"\x00\xff\n"
            (source / name).write_bytes(data)
            output = run(action, "--account", alias, name, name + ".copy",
                         success=True, expected_host=alias + "-host")
            assert output == hashlib.sha256(data).hexdigest().encode() + b"\n", output
            assert (dest / (name + ".copy")).read_bytes() == data
            # Neither transfer path should survive in job metadata or logs.
            assert not any((root / "state" / "jobs").glob("*"))
