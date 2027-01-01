"""Exercise the SSH CLI through a local stand-in for the remote login shell."""
import json
import os
from pathlib import Path
import shlex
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
case "$3" in *private-python-source*|*private-stdin-bytes*) exit 92 ;; esac
if [ -n "$DISCONNECT" ]; then
    echo 'connection lost' >&2
    exit "$DISCONNECT"
fi
cd "$HOME/remote"
export PATH="$HOME/remote:/usr/bin:/bin"
if [ -n "${CHECK_STDIN:-}" ]; then
    # Check before the CLI can remove a staged script during job cleanup.
    for job in "$STRATO_STATE"/jobs/*; do
        [ -d "$job" ] && [ ! -e "$job/script" ] || exit 91
    done
    cat > "$HOME/received"
    if [ "$CHECK_STDIN" = short ]; then
        # Remove the last byte even when the script or input spans many lines.
        python3 -I -S -c 'import sys; sys.stdout.buffer.write(sys.stdin.buffer.read()[:-1])' \
            < "$HOME/received" > "$HOME/truncated"
        exec < "$HOME/truncated"
    elif [ "$CHECK_STDIN" = surplus ]; then
        printf x >> "$HOME/received"
        exec < "$HOME/received"
    elif [ "$CHECK_STDIN" = truncate ]; then
        if [ -s "$HOME/received" ]; then
            head -n 1 "$HOME/received" > "$HOME/truncated"
        else
            # An explicit zero-byte frame must also reject unexpected data.
            printf x > "$HOME/truncated"
        fi
        exec < "$HOME/truncated"
    else
        exec < "$HOME/received"
    fi
fi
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


def ssh_env(root, disconnect=None):
    remote = root / "remote"
    remote.mkdir()
    (remote / "timeout").symlink_to(Path(gnu_timeout).absolute())
    ssh = root / "ssh"
    ssh.write_text(fake)
    ssh.chmod(0o700)
    # Only the stand-in is reachable on the client's PATH.
    return dict(HOME=str(root), PATH=str(root), STRATO_STATE=str(root / "state"),
                DISCONNECT=str(disconnect) if disconnect else "")


def check(argv, *, host="build", script=None, cwd=None, code=0, disconnect=None, profile=False,
          stdin=None, truncate=False, stdout=b"", stderr=b"", python=False, capture=None,
          payload=None, storage=None, brief=False):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        store = root / "state"
        env = ssh_env(root, disconnect)
        args = [cli, "run", "--provider", "ssh", "-w", host]
        if brief:
            args.append("--brief")
        option = "--python" if python else "--script"
        interpreter = root / "remote" / "python3"
        if storage:
            # Exercise the real isolated staging command. A non-directory rules
            # out all temporary paths, including /tmp and cwd, even as root.
            env.update(REAL_PYTHON=sys.executable, STORAGE=storage)
            interpreter.write_text("""#!/bin/sh
exec "$REAL_PYTHON" -I -S -c 'import os, sys, tempfile
sys.argv = sys.argv[sys.argv.index("-c", 1):]
mode = os.environ["STORAGE"]
tempfile.tempdir = os.environ["HOME"] if mode == "file" else os.devnull
if mode != "memory":
    def denied(*args): raise PermissionError("memfd disabled")
    os.memfd_create = denied
exec(sys.argv.pop(1))' "$@"
""")
            interpreter.chmod(0o700)
        elif python or payload is not None:
            interpreter.symlink_to(sys.executable)
        if payload is not None:
            (root / "binary input").write_bytes(payload)
            args.extend(["--stdin", "binary input"])
        if capture is not None:
            args.extend(["--capture", str(capture)])
        if script is not None:
            (root / "local script").write_text(script)
            args.extend([option, "local script"])
        if stdin is not None:
            args.extend([option, "-"])
        # Leave the SSH pipe intact for commands and file scripts. Record
        # piped source to verify the wire format, or damage a transfer on demand.
        inspect_wire = (stdin is not None or truncate) and capture is None
        if inspect_wire:
            env["CHECK_STDIN"] = "truncate" if truncate else "1"
        if cwd is not None:
            (root / "remote" / cwd).mkdir()
            args.extend(["--cwd", cwd])

        result = subprocess.run([*args, "--", *argv], cwd=root, env=env,
                                input=stdin, capture_output=True, timeout=10)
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
        if inspect_wire:
            wire = (payload or b"") + (stdin if stdin is not None else (script or "").encode())
            assert (root / "received").read_bytes() == wire, result
            if truncate:
                damaged = wire.splitlines(keepends=True)[0] if wire else b"x"
                assert (root / "truncated").read_bytes() == damaged
        listing = subprocess.run([cli, "list", "--json"], cwd=root, env=env,
                                 capture_output=True, check=True, timeout=5)
        [job] = json.loads(listing.stdout)
        unknown = disconnect or truncate or storage == "blocked"
        state = "unknown" if unknown else "failed" if code else "done"
        assert job["state"] == state, job
        assert job["exit"] == (None if unknown else code), job
        if python:
            assert job["python_script"] is True and job["script"] is True, job
            assert b"private-python-source" not in listing.stdout + result.stdout + result.stderr
        if capture is not None:
            assert job["capture"] is True and job["tail"] == capture, job
            assert job["stdout_dropped"] == max(0, len(stdout) - capture), job
            assert job["stderr_dropped"] == max(0, len(stderr) - capture), job
            stdout = stdout[-capture:] if capture else b""
            stderr = stderr[-capture:] if capture else b""
        if brief:
            line = f"{job['id']}\t{state}\t{'-' if unknown else code}"
            if job.get("stdout_dropped") or job.get("stderr_dropped"):
                line += f"\t{job['stdout_dropped']}\t{job['stderr_dropped']}"
            assert (result.stdout, result.stderr) == ((line + "\n").encode(), b""), result
            assert result.returncode == (125 if unknown else code), result
        elif python and not truncate:
            assert (result.stdout, result.stderr) == (stdout, stderr), result
        [out] = store.rglob("stdout")
        assert out.read_bytes() == stdout, result
        diagnostic = out.with_name("stderr").read_bytes()
        if storage == "blocked":
            # The temporary-file error varies with the platform.
            assert b"private-stdin-bytes" not in diagnostic + result.stdout + result.stderr, result
        else:
            assert diagnostic == stderr, result


def check_batch():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        env = ssh_env(root)
        # A retry could overwrite both job logs. Record each execution separately.
        program = r'''
printf '%s\n' "$1" >> runs
printf '%s\000' "$@"
printf '%s\000' "$2" "$1" >&2
if [ "$1" = slow ]; then exec sleep 5; fi
'''
        literal = ["雪 '🚀' e\u0301", "", "a\nb", r"two\\slashes", "$(touch injected)"]
        labels = ["slow", "next"]
        rows = [["--provider", "ssh", "-w", "build", "--timeout", "1", "--tail", "1",
                 "--", "/bin/sh", "-c", program, "sh", label, *literal] for label in labels]
        manifest = root / "batch.json"
        manifest.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        result = subprocess.run([cli, "batch", manifest, "--jobs", "1", "--json"],
                                cwd=root, env=env, capture_output=True, timeout=10)
        assert result.returncode == 124, result
        jobs = json.loads(result.stdout)
        assert [(j["state"], j["exit"]) for j in jobs] == [("failed", 124), ("done", 0)], jobs
        assert (root / "remote" / "runs").read_text().splitlines() == labels, jobs
        assert not list(root.rglob("injected")), jobs
        for job, label in zip(jobs, labels):
            folder = root / "state" / "jobs" / job["id"]
            assert (folder / "stdout").read_bytes() == b"".join(
                arg.encode() + b"\0" for arg in [label, *literal]), job
            assert (folder / "stderr").read_bytes() == f"{literal[0]}\0{label}\0".encode(), job

        # Compact output preserves omission counts even when only stderr is cut.
        (root / "remote" / "python3").symlink_to(sys.executable)
        capture = ["--provider", "ssh", "-w", "build", "--capture", "3", "--", "/bin/sh", "-c"]
        manifest.write_text(json.dumps([capture + ["printf good; printf warning >&2"],
                                        capture + ["printf err0 >&2; exit 7"]]))
        brief = subprocess.run([cli, "batch", manifest, "--brief"], cwd=root, env=env,
                               capture_output=True, timeout=10)
        assert brief.returncode == 7 and not brief.stderr, brief
        lines = brief.stdout.splitlines()
        assert [line[16:] for line in lines] == [b"\tdone\t0\t1\t4", b"\tfailed\t7\t0\t1"], brief
        for line, outputs in zip(lines, [(b"ood", b"ing"), (b"", b"rr0")]):
            folder = root / "state" / "jobs" / line[:16].decode()
            assert tuple((folder / name).read_bytes() for name in ("stdout", "stderr")) == outputs


def check_large_status():
    # Give the idle cancellation watch a chance to arm, then alternate 64 KiB
    # bursts on both pipes. The real trailer crosses the 1 MiB file boundary.
    writer = """
import sys, time
time.sleep(0.08)
marker = b"stratopass-status=254"
for i in range(16):
    sys.stdout.buffer.write(bytes([i]) * 65536)
    size = 65536 if i < 15 else 65536 - len(marker) - 7
    sys.stderr.buffer.write(bytes([128 + i]) * size)
sys.stderr.buffer.write(marker)
raise SystemExit(255)
"""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        env = ssh_env(root)
        result = subprocess.run([cli, "run", "--provider", "ssh", "-w", "build", "--json", "--",
                                 sys.executable, "-I", "-S", "-c", writer], cwd=root, env=env,
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
        assert result.returncode == 255 and not result.stderr, result
        job = json.loads(result.stdout)
        assert (job["state"], job["exit"]) == ("failed", 255), job

        # Strip only the wrapper's trailer. The user's lookalike must survive.
        folder = root / "state" / "jobs" / job["id"]
        out = b"".join(bytes([i]) * 65536 for i in range(16))
        err = b"".join(bytes([i]) * 65536 for i in range(128, 144))
        marker = b"stratopass-status=254"
        err = err[:-len(marker) - 7] + marker
        assert (folder / "stdout").read_bytes() == out
        assert (folder / "stderr").read_bytes() == err
        tail = subprocess.run([cli, "result", job["id"], "--tail", "512"], cwd=root, env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
        assert (tail.returncode, tail.stdout, tail.stderr) == (255, out[-512:], err[-512:]), tail


def check_one_file():
    # Run the reference guide's command through direct SSH and the receipt packet.
    guide = (Path(__file__).resolve().parents[1] / "docs" / "reference.md").read_text(encoding="utf-8")
    example = next(line for line in guide.splitlines() if line.startswith("stratopass run --account NAME --file main.cpp "))
    invocation = shlex.split(example)[4:]
    assert invocation[:2] == ["--file", "main.cpp"] and invocation[-1] == "two words"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        env = ssh_env(root)
        remote = root / "remote"
        (remote / "python3").symlink_to(sys.executable)
        source = root / "main.cpp"
        source.write_bytes(br"""#include <cstdio>
int main(int argc, char **argv) {
    if (std::getchar() != EOF) return 91;
    for (int i = 1; i < argc; ++i) std::printf("%s%c", argv[i], 0);
    return 23;
}
""")
        args = ["two words", "", "a'b", "$(touch injected)", "$HOME", "--"]
        expected = b"".join(arg.encode() + b"\0" for arg in args)

        def run(options, code, output):
            before = set(remote.iterdir())
            cmd = [cli, "run", "--provider", "ssh", "-w", "build", "--json",
                   *options, *invocation, *args[1:]]
            result = subprocess.run(cmd, stdin=subprocess.DEVNULL, cwd=root, env=env,
                                    capture_output=True, timeout=15)
            assert result.returncode == code and not result.stderr, result
            job = json.loads(result.stdout)
            assert (job["state"], job["exit"]) == ("failed", code), job
            folder = root / "state" / "jobs" / job["id"]
            assert (folder / "stdout").read_bytes() == output
            assert set(remote.iterdir()) == before and not list(root.rglob("injected"))

        if shutil.which("c++", path="/usr/bin:/bin"):
            run([], 23, expected)
            run(["--capture", "512"], 23, expected)
        # A compiler error must not turn into Python's generic exception status.
        compiler = remote / "c++"
        compiler.write_text("#!/bin/sh\nexit 37\n")
        compiler.chmod(0o700)
        run([], 37, b"")
        run(["--capture", "512"], 37, b"")


def check_files():
    # Both SSH modes must stage the same bytes without changing the target checkout.
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        env = ssh_env(root)
        remote = root / "remote"
        (remote / "python3").symlink_to(sys.executable)
        name = "inputs/a ' $(touch injected).bin"
        (root / "inputs").mkdir()
        data = b"\0private-stdin-bytes\xff\r\n" * 128
        (root / name).write_bytes(data)
        (root / "read.py").write_text(
            "from pathlib import Path\nimport sys\n"
            "assert not sys.stdin.buffer.read() and Path.cwd().parent.name == 'remote'\n"
            f"sys.stdout.buffer.write(Path({name!r}).read_bytes())\n"
            "sys.stderr.buffer.write(b'error\\0')\nsys.exit(23)\n")
        for mode in ([], ["--capture", "512"]):
            cmd = [cli, "run", "--provider", "ssh", "-w", "build", "--cwd", ".", *mode,
                   "--file", "read.py", "--file", name, "--", "python3", "read.py"]
            before = set(remote.iterdir())
            p = subprocess.run(cmd, cwd=root, env=env, capture_output=True, timeout=15)
            assert (p.returncode, p.stderr) == (23, b"error\0"), (p.returncode, p.stderr[:200])
            assert p.stdout == (data[-512:] if mode else data)
            assert set(remote.iterdir()) == before and not list(root.rglob("injected"))

        # A short upload cannot start a program or masquerade as a genuine exit 125.
        for provider in ("ssh", "codex"):
            prefix = [cli, "run", "--json", "--provider", provider, "-w", "build",
                      "--file", "read.py", "--file", name, "--", "python3", "-c"]
            for cut in (True, False):
                marker = root / "started"
                probe = "from pathlib import Path; Path(" + repr(str(marker)) + ").touch(); raise SystemExit(125)"
                test_env = dict(env, CHECK_STDIN="truncate" if cut else "keep")
                p = subprocess.run([*prefix, probe], cwd=root, env=test_env, capture_output=True, timeout=15)
                assert p.returncode == 125 and marker.exists() == (not cut), (p.returncode, p.stderr[:200])
                job = json.loads(p.stdout)
                expected = ("unknown", None) if cut else ("failed", 125)
                assert (job["state"], job["exit"]) == expected
                assert b"private-stdin-bytes" not in p.stdout + p.stderr
                if not cut:
                    marker.unlink()
                assert set(remote.iterdir()) == before


def check_capture_inputs():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        env = ssh_env(root)
        (root / "remote" / "python3").symlink_to(sys.executable)
        body = b"\0\xff\n" + bytes(range(256)) * 700
        marker = root / "started"
        script = ("import sys\nopen(" + repr(str(marker)) + ", 'xb').close()\n"
                  "sys.stdout.buffer.write(sys.stdin.buffer.read())\n"
                  "sys.stderr.buffer.write(b'err\\xff')\nraise SystemExit(125)\n").encode()
        # Cover a plain script and a compressed script large enough to need a file.
        # The small input tests the prefilled pipe and the large one requires streaming.
        large = script + b"#" * 120000
        for source, data in ((script, body[:512]), (script, body), (large, b""), (large, body)):
            (root / "input").write_bytes(data)
            args = [cli, "run", "--provider", "ssh", "-w", "build", "--json", "--capture", "17",
                    "--python", "-", "--stdin", "input"]
            for mode in ("short", "surplus", "keep"):
                p = subprocess.run(args, input=source, cwd=root, env=dict(env, CHECK_STDIN=mode),
                                   capture_output=True, timeout=12)
                assert p.returncode == 125 and marker.exists() == (mode == "keep"), (p.stdout, p.stderr)
                m = json.loads(p.stdout)
                if mode != "keep":
                    assert (m["state"], m["exit"]) == ("unknown", None)
                    continue
                assert (m["state"], m["exit"]) == ("failed", 125)
                job = root / "state" / "jobs" / m["id"]
                assert (job / "stdout").read_bytes() == data[-17:]
                assert (job / "stderr").read_bytes() == b"err\xff"
                assert m["stdout_dropped"] == max(0, len(data) - 17) and not m["stderr_dropped"]
                marker.unlink()


check_capture_inputs()
check_files()
check_one_file()
check_batch()
check_large_status()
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

check(args, stdin="""printf '%s\\0' "$@"
printf 'café\r\n' >&2""".encode(), stdout=expected, stderr="café\r\n".encode())

# A command reading stdin must not eat the remaining script.
check([], script="cat\nprintf '%s' reached\n", stdout=b"reached")
check([], stdin=b"read line && exit 99\nprintf '%s' reached\n", stdout=b"reached")
# A clean EOF after a complete command must fail before that command creates the marker.
check([], stdin=b"printf partial > injected\nexit 0\n", truncate=True, code=125)

# Python source must travel separately from both the login command and program arguments.
python_script = "# private-python-source\n" + "#" * (160 * 1024) + r"""
import os, sys
assert sys.stdin.buffer.read() == b""
sys.stdout.buffer.write(b"".join(os.fsencode(arg) + b"\0" for arg in sys.argv[1:]))
sys.stderr.buffer.write(os.fsencode(os.path.basename(os.getcwd())) + b"\0\xff")
sys.exit(255)
"""
python_args = ["-c", "--", "--python", *args]
python_out = b"-c\0--\0--python\0" + expected
python_err = directory.encode() + b"\0\xff"
check(python_args, python=True, stdin=python_script.encode(), cwd=directory, code=255,
      stdout=python_out, stderr=python_err)
check(python_args, python=True, script=python_script, cwd=directory, code=255, capture=17,
      stdout=python_out, stderr=python_err)
check([], python=True, stdin=b'import sys\nassert sys.argv == ["-"]\nif hasattr(sys,"orig_argv"): assert sys.orig_argv[1:] == ["-X","utf8","-"]\n')
# Distinguish a confirmed Python exit 125 from a short upload that must never run.
check([], python=True, script='print("ran")\nraise SystemExit(125)', code=125, stdout=b"ran\n")
check([], python=True, stdin=b'open("injected", "w").close()\nraise SystemExit(0)\n',
      truncate=True, code=125)

# Runtime bytes precede source. Neither newlines nor NULs delimit either frame.
binary = b"touch injected\n# private-stdin-bytes\n" + bytes(range(256)) * 600 + b"\r\n\0\0"
check(["/bin/cat"], payload=binary, stdout=binary)
check(["/bin/cat"], payload=b"")
check(["/bin/sh", "-c", "exit 125"], payload=binary, code=125)
# Close stdin without reading. Preserve both binary logs and the high exit.
close_stdin = ["/bin/sh", "-c", r"exec 0<&-; printf 'out\000'; printf 'err\000' >&2; exit 255"]
for limit in (None, 3):
    check(close_stdin, payload=binary, capture=limit, code=255, stdout=b"out\0", stderr=b"err\0")

# Fill stdout before reading stdin, then reject the remaining input and fill
# stderr. SSH stages raw stdin, while --capture pumps all three pipes at once.
pending = binary * 6
burst = bytes(range(256)) * 1024
partial_reader = r"""
import os, sys
burst = bytes(range(256)) * 1024
sys.stdout.buffer.write(burst)
sys.stdout.buffer.flush()
prefix = sys.stdin.buffer.read(8191)
os.close(0)
sys.stderr.buffer.write(burst[::-1] + b"err\xff\0")
sys.stderr.buffer.flush()
sys.stdout.buffer.write(prefix + b"out\0")
raise SystemExit(255)
"""
# 8197 retains the whole prefix and the last two bytes of the first burst.
for limit in (None, 0, 513, 8197):
    check([], python=True, script=partial_reader, payload=pending, capture=limit, code=255,
          stdout=burst + pending[:8191] + b"out\0", stderr=burst[::-1] + b"err\xff\0")

check(["/bin/cat"], payload=binary, storage="file", stdout=binary)
check(["/bin/sh", "-c", "touch injected"], payload=binary, storage="blocked", code=125)
if sys.platform.startswith("linux"):
    try:
        os.close(os.memfd_create("probe"))
    except (AttributeError, OSError):
        pass  # The interpreter or sandbox cannot create memory-backed files.
    else:
        check(["/bin/cat"], payload=binary, storage="memory", stdout=binary)

check(args, script=r'''printf '%s\0' "$0" "$@"
cat
printf 'err\000stratopass-status=255' >&2
exit 254''', payload=binary, cwd=directory, code=254,
      stdout=b"/bin/sh\0" + expected + binary, stderr=b"err\0stratopass-status=255")

reader = rb"""# private-python-source
import os, sys
assert sys.argv[0] == "-" and "src" not in globals()
sys.stdout.buffer.write(b"".join(os.fsencode(arg) + b"\0" for arg in sys.argv[1:]))
sys.stdout.buffer.write(sys.stdin.buffer.read())
sys.stderr.buffer.write(b"err\xff\0")
raise SystemExit(255)"""
check(python_args, python=True, stdin=reader, payload=binary, cwd=directory,
      code=255, stdout=python_out + binary, stderr=b"err\xff\0")
check([], python=True, script='import sys; assert not sys.stdin.buffer.read()', payload=b"")
check([], script="cat", payload=binary, capture=17, stdout=binary)

# Reject incomplete stdin, surplus bytes for empty stdin, and incomplete source
# even when the first line alone would be a valid, side-effecting program.
# Drop exactly the last binary byte after a complete 64 KiB staging read.
for data in (b"first\nsecond", b"x" * 65535 + b"\n\0", b""):
    check(["/bin/sh", "-c", "touch injected"], payload=data, truncate=True, code=125)
check([], script="touch injected\nexit 0", payload=b"\0abc", truncate=True, code=125)
check([], python=True, stdin=b'open("injected","w").close()\npass', payload=b"",
      truncate=True, code=125)

for code in (125, 254, 255):
    check([], stdin=f"printf .; printf err >&2; exit {code}".encode(), code=code,
          stdout=b".", stderr=b"err")
# Keep large scripts off the command line and literal here-doc contents intact.
check(args, script="#" * (160 * 1024) + """
cat <<'LITERAL'
$HOME $(touch injected)
LITERAL
printf '%s\\0' "$@"
""", stdout=b"$HOME $(touch injected)\n" + expected)
# The stand-in and the client share only this test's temporary job store.
# A direct SSH dispatch must be on record before the command starts.
check([sys.executable, "-I", "-S", "-c", """
import json, os
from pathlib import Path
[record] = (Path(os.environ["STRATO_STATE"]) / "jobs").glob("*/meta.json")
job = json.loads(record.read_bytes())
assert job["state"] == "submitting" and job["exit"] is None
assert job["started_ms"] >= job["created_ms"] > 0
"""])
check(["/bin/sh", "-c", "exit 17"], code=17)
check(["/bin/sh", "-c", "printf abcdef; printf xyz >&2; exit 23"], code=23,
      capture=2, stdout=b"abcdef", stderr=b"xyz", brief=True)
check(["true"], disconnect=255, stderr=b"connection lost\n", brief=True)
for code in (254, 255):
    # User bytes resembling the wrapper's status record must survive verbatim.
    check(["/bin/sh", "-c", rf"printf 'x\000stratopass-status=255' >&2; exit {code}"],
          code=code, stderr=b"x\0stratopass-status=255")
    check(["true"], disconnect=code, stderr=b"connection lost\n")

check(["/bin/sh","-c","printf before >&2; kill -TERM $$"], code=143, stderr=b"before")
