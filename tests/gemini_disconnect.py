"""Collect a final frame, a saved reply or a clipped reply in a private tmux."""
from hashlib import shake_256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

if not sys.platform.startswith("linux") or not shutil.which("tmux"):
    sys.exit(0)

cli = Path(sys.argv[1]).resolve()
conversation = "cb0b1d58-5a20-495c-a000-b80bce178068"
driver = r'''
import json, os, select, shlex, subprocess, sys, time, tty
from pathlib import Path

root = Path(__file__).parent
if sys.argv[1:] == ["--version"]:
    print("1.6.7")
    sys.exit()
assert sys.argv[-3:] == ["--remote-agent", "--resume", conversation]
assert json.loads(sys.argv[sys.argv.index("--settings") + 1])["runningLightSpeed"] == "off"
tty.setraw(0)
recovery = (root / "clients").exists()
if not recovery:
    (root / "columns").write_text(str(os.get_terminal_size(0).columns))
with (root / "clients").open("a") as log:
    print(conversation, file=log)

def draw(body):
    title = "\033]2;stratopass idle " + conversation + "\007"
    sys.stdout.write(title + "\033[2J\033[H" + body)
    sys.stdout.flush()

receipt = root / "receipt"
if recovery:
    assert not retained, "The final frame was already visible"
    if fetch == "switched":
        conversation = conversation[:-1] + "9"
        draw("Ready\r\nremote workspace")
        if select.select([0], [], [], 5)[0] and os.read(0, 1):
            (root / "unexpected_key").touch()
        sys.exit()
if resize:
    # As in agy's full-screen UI, clearing the alternate screen must
    # not leave prompt rows in tmux scrollback.
    sys.stdout.write("\033[?1049h")
draw("Ready\r\nremote workspace")
assert os.read(0, 1) == b"!"
draw("activated bash mode")
payload = bytearray()
while True:
    chunk = os.read(0, 65536)
    assert chunk
    if chunk == b"\r":
        break
    payload.extend(chunk)
    if len(payload) > 1000:
        draw(f"! [Pasted text #1 {len(payload)} chars]\r\nactivated bash mode")
    else:
        # agy shows shorter pastes inline and wraps them itself.
        text, width = "! " + payload.decode(), os.get_terminal_size(0).columns - 4
        draw("\r\n".join(text[i:i + width] for i in range(0, len(text), width)) + "\r\nactivated bash mode")
args = shlex.split(payload.decode("ascii"))
assert len(args) == 4 and args[:3] == ["python3", "-I", "-c"]
if recovery:
    # Current clients forget earlier output. Only a lookup may follow.
    job, = (root / "state" / "jobs").iterdir()
    assert job.name.encode() not in payload
    (root / "go").touch()
    reply = subprocess.check_output(args, stdin=subprocess.DEVNULL, timeout=10).decode().strip()
    width, height = os.get_terminal_size(0)
    if fetch == "clipped":
        draw(reply[-3000:] + "\r\nremote workspace")
        deadline = time.monotonic() + 6
        while os.get_terminal_size(0).columns == width:
            assert time.monotonic() < deadline
            time.sleep(0.02)
    draw(payload.decode() + "\r\n" + reply + "\r\nremote workspace")
    if select.select([0], [], [], 8)[0] and os.read(0, 1):
        (root / "unexpected_key").touch()
    sys.exit()
if fetch == "running":
    # The remote program outlives this client.
    subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, start_new_session=True)
    while not (root / "runs").exists():
        time.sleep(0.02)
    sys.exit()
if fetch == "missing":
    (root / "runs").write_bytes(b"x")
    sys.exit()
receipt.write_bytes(subprocess.check_output(args, stdin=subprocess.DEVNULL, timeout=5))
if resize:
    # This client retains only the visible tail. Redrawing the *same*
    # conversation at full width is the only way to see the whole packet.
    packet = receipt.read_text().strip()
    initial, rows = os.get_terminal_size(0)
    assert (initial == 4096 if resize == "tall" else initial <= 512) and len(packet) > initial * rows
    end = packet[-min(18000, initial * (rows - 3)):]
    if resize == "conflict":
        end = end[:500] + ("B" if end[500] == "A" else "A") + end[501:]
    draw(end + "\r\nremote workspace")
    deadline = time.monotonic() + 6
    while tuple(os.get_terminal_size(0)) == (initial, rows):
        if select.select([0], [], [], 0.02)[0]:
            (root / "unexpected_key").touch()
            sys.exit(1)
        assert time.monotonic() < deadline
    width, height = os.get_terminal_size(0)
    assert width * (height - 2) > len(packet)
    (root / "resized").write_text(str(width))
    if resize == "switched":
        conversation = conversation[:-1] + "9"
    draw(packet + "\r\nremote workspace")
    if select.select([0], [], [], 15 if resize == "tall" else 5)[0] and os.read(0, 1):
        (root / "unexpected_key").touch()
elif retained:
    # The provider exits before the next poll and never saves this reply
    # to its conversation. An extra top row allows for tmux's exit notice.
    draw("\r\n" + receipt.read_text().strip() + "\r\nremote workspace")
# Otherwise the pane still shows the paste, without the actual result.
'''


def check(root, retained, resize=None, *, tail=4500, fetch=None):
    tmp = str(root)
    agy = root / "agy"
    agy.write_text(f"#!{sys.executable} -IS\nconversation={conversation!r}\n"
                   f"retained={retained!r}\nresize={resize!r}\nfetch={fetch!r}\n" + driver)
    agy.chmod(0o700)
    env = dict(PATH=tmp + os.pathsep + os.environ["PATH"], HOME=tmp,
               STRATO_STATE=str(root / "state"), LANG="C.UTF-8")
    # Use incompressible bytes so the resize test still has to redraw.
    out = shake_256(b"out").digest(tail + 300)
    err = b"" if resize == "stdout-only" else shake_256(b"err").digest(tail + 500)
    program = ("from pathlib import Path; import hashlib, sys, time; "
               "Path.home().joinpath('runs').open('ab').write(b'x'); "
               + ("[time.sleep(0.05) for _ in iter(Path.home().joinpath('go').exists, True)]; " if fetch == "running" else "") +
               f"sys.stdout.buffer.write(hashlib.shake_256(b'out').digest({len(out)})); "
               f"sys.stderr.buffer.write(hashlib.shake_256(b'err').digest({len(err)})); sys.exit(23)")
    result = subprocess.run([cli, "run", "--provider", "gemini", "-w", conversation,
                             "--tail", str(tail), "--", sys.executable, "-I", "-c", program],
                            stdin=subprocess.DEVNULL, cwd=tmp, env=env, capture_output=True, timeout=30)
    job, = json.loads(subprocess.check_output([cli, "list", "--json"], cwd=tmp, env=env, timeout=5))
    assert (root / "runs").read_bytes() == b"x" and not (root / "unexpected_key").exists()
    if resize:
        assert job["terminal_cpu_limit_s"] == budget
        assert int((root / "columns").read_text()) == (4096 if resize == "tall" else 160)
        assert (root / "resized").exists() and job.get("terminal_resized") is True, job
        assert (root / "clients").read_text().splitlines() == [conversation]
        width = int((root / "resized").read_text())
        if resize == "stdout-only":
            assert width <= 1152, width
        elif tail == 44500:
            assert width >= 2048, width
        if resize in ("switched", "conflict"):
            assert job["state"] == "unknown" and result.returncode == 125 and not result.stdout, job
            assert ("Conflicting" if resize == "conflict" else "session changed") in job["message"]
            return
    if fetch in ("missing", "switched"):
        assert job["state"] == "unknown" and result.returncode == 125 and not result.stdout, job
        assert ("disconnected" if fetch == "missing" else "session changed") in job["message"], job
        assert job["terminal_reopened"] is True and job["terminal_loss"] == "client_exit", job
        return
    expected = (23, out[-tail:], err[-tail:])
    assert (result.returncode, result.stdout, result.stderr) == expected, (
        result.returncode, len(result.stdout), len(result.stderr), job.get("message"))
    assert (job["stdout_dropped"], job["stderr_dropped"]) == (300, max(0, len(err) - tail))
    assert resize == "tall" or int((root / "columns").read_text()) <= 512, "oversized initial terminal"
    assert (root / "clients").read_text().splitlines() == [conversation] * (1 if retained else 2)
    if retained and not resize and tail == 44500:
        assert not job.get("terminal_resized")
    assert job.get("terminal_reopened") is (None if retained else True)
    assert job.get("terminal_loss") == (None if retained else "client_exit"), job
    assert job["state"] == "failed" and job["exit"] == 23 and job["remote_id"] == conversation


# The client exits with a complete packet split between the pane and history.
# The visible suffix alone is insufficient. Never start another conversation.
with tempfile.TemporaryDirectory() as tmp:
    check(Path(tmp), True, tail=44500)

with tempfile.TemporaryDirectory() as tmp:
    check(Path(tmp), True)

# After losing the client, read the receipt saved on the VM without rerunning the job.
for fetch in ("saved", "running", "clipped", "missing", "switched"):
    with tempfile.TemporaryDirectory() as tmp:
        check(Path(tmp), False, fetch=fetch)

# Exercise the original tmux pane under a small CPU allowance. Only this
# test process and its children inherit the lowered soft limit.
import resource

soft, hard = resource.getrlimit(resource.RLIMIT_CPU)
budget = 5 if soft == resource.RLIM_INFINITY else min(soft, 5)
resource.setrlimit(resource.RLIMIT_CPU, (budget, hard))
for mode in ("complete", "stdout-only", "switched", "conflict"):
    with tempfile.TemporaryDirectory() as tmp:
        check(Path(tmp), True, mode, tail=44500)

# Both conventional limits may need a redraw for two full binary streams.
for limit in (4096, 4500):
    with tempfile.TemporaryDirectory() as tmp:
        check(Path(tmp), True, "complete", tail=limit)

# A reply larger than the widest pane needs more rows.
with tempfile.TemporaryDirectory() as tmp:
    check(Path(tmp), True, "tall", tail=140000)
