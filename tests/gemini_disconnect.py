"""Lose the client before collection, with and without a final frame in tmux."""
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
import json, os, select, shlex, subprocess, sys, tty
from pathlib import Path

root = Path(__file__).parent
if sys.argv[1:] == ["--version"]:
    print("1.6.7")
    sys.exit()
assert sys.argv[-3:] == ["--remote-agent", "--resume", conversation]
assert json.loads(sys.argv[sys.argv.index("--settings") + 1])["runningLightSpeed"] == "off"
tty.setraw(0)
(root / "columns").write_text(str(os.get_terminal_size(0).columns))
with (root / "clients").open("a") as log:
    print(conversation, file=log)

def draw(body):
    title = "\033]2;stratopass idle " + conversation + "\007"
    sys.stdout.write(title + "\033[2J\033[H" + body)
    sys.stdout.flush()

receipt = root / "receipt"
if receipt.exists():
    assert not retained, "The final frame was already visible"
    # Loading a long conversation can outlast a ten-second reconnect.
    sys.stdout.write("Loading conversation")
    sys.stdout.flush()
    if select.select([0], [], [], 10.5)[0]:
        (root / "unexpected_key").touch()
        sys.exit(1)
    # An idle title and the prompt can arrive before the conversation redraw.
    draw("Ready\r\nremote workspace")
    if select.select([0], [], [], 0.8)[0]:
        (root / "unexpected_key").touch()
        sys.exit(1)
    draw(receipt.read_text().strip() + "\r\nremote workspace")
    if select.select([0], [], [], 8)[0] and os.read(0, 1):
        (root / "unexpected_key").touch()
    sys.exit()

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
    draw(f"! [Pasted text #1 {len(payload)} chars]\r\nactivated bash mode")
args = shlex.split(payload.decode("ascii"))
assert len(args) == 4 and args[:3] == ["python3", "-I", "-c"]
receipt.write_bytes(subprocess.check_output(args, stdin=subprocess.DEVNULL, timeout=5))
if retained:
    # The provider exits before the next poll and never saves this reply
    # to its conversation. An extra top row allows for tmux's exit notice.
    draw("\r\n" + receipt.read_text().strip() + "\r\nremote workspace")
# Otherwise the pane still shows the paste, without the actual result.
'''


def check(root, retained):
    tmp = str(root)
    agy = root / "agy"
    agy.write_text(f"#!{sys.executable} -IS\nconversation={conversation!r}\nretained={retained!r}\n" + driver)
    agy.chmod(0o700)
    env = dict(PATH=tmp + os.pathsep + os.environ["PATH"], HOME=tmp,
               STRATO_STATE=str(root / "state"), LANG="C.UTF-8")
    program = ("from pathlib import Path; import sys; "
               "Path.home().joinpath('runs').open('ab').write(b'x'); "
               "sys.stdout.buffer.write(b'payload\\0' * 600); "
               "sys.stderr.write('diagnostic' * 500); sys.exit(23)")
    result = subprocess.run([cli, "run", "--provider", "gemini", "-w", conversation,
                             "--tail", "4500", "--", sys.executable, "-I", "-c", program],
                            stdin=subprocess.DEVNULL, cwd=tmp, env=env, capture_output=True, timeout=30)
    job, = json.loads(subprocess.check_output([cli, "list", "--json"], cwd=tmp, env=env, timeout=5))
    assert (root / "runs").read_bytes() == b"x" and not (root / "unexpected_key").exists()
    expected = (23, (b"payload\0" * 600)[-4500:], (b"diagnostic" * 500)[-4500:])
    assert (result.returncode, result.stdout, result.stderr) == expected, (
        result.returncode, len(result.stdout), len(result.stderr), job.get("message"))
    assert (job["stdout_dropped"], job["stderr_dropped"]) == (300, 500)
    assert int((root / "columns").read_text()) <= 512, "oversized terminal for short tails"
    assert (root / "clients").read_text().splitlines() == [conversation] * (1 if retained else 2)
    assert job.get("terminal_reopened") is (None if retained else True)
    assert job.get("terminal_loss") == (None if retained else "client_exit"), job
    assert job["state"] == "failed" and job["exit"] == 23 and job["remote_id"] == conversation


for retained in (True, False):
    with tempfile.TemporaryDirectory() as tmp:
        check(Path(tmp), retained)
