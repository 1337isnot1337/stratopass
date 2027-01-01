"""Cancel a job at precise points in an offline Gemini terminal."""
from hashlib import sha256
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import time


SESSION = "1638d27f-21fe-49b3-89ce-ec8fa85aed61"
TOOL = r"""#!/bin/sh
set -eu
cd "$HOME"
stop_here() {
    printf x >notify
    # The CLI should interrupt this read. Do not execute the pasted command.
    : <block
    exit 1
}
case "$0" in
  *agy) [ "$1" = --version ]; printf '1.6.7\n'; exit 0 ;;
  *tmux) shift 5 ;;
  *) exit 1 ;;
esac
case "$1" in
  new-session) printf 'remote workspace\n' >pane ;;
  display-message) printf 'stratopass idle @SESSION@\n' ;;
  capture-pane)
    if [ -e entered ]; then
        printf x >>reads
        if [ -e capture ]; then stop_here; fi
        printf 'working\n0\n'
        if [ -e waiting ] && [ "$(/bin/cat reads)" = xxxx ]; then printf x >notify; fi
    else
        /bin/cat pane
    fi ;;
  load-buffer) /bin/cat >wire; if [ -e before ]; then stop_here; fi ;;
  paste-buffer) printf '! %s\nactivated bash mode\n' "$(/bin/cat wire)" >pane ;;
  send-keys)
    case "$2" in
      -l) [ "$3" = '!' ]; printf '!\nactivated bash mode\n' >pane ;;
      Enter) printf x >>entered; if [ -e entering ]; then stop_here; fi ;;
      *) exit 1 ;;
    esac ;;
  set-hook|kill-server) : ;;
  *) exit 1 ;;
esac
""".replace("@SESSION@", SESSION)


def sample(binary, point):
    with tempfile.TemporaryDirectory(prefix="cancel gemini ") as tmp:
        root = Path(tmp).resolve()
        state = root / "state"
        env = dict(HOME=str(root), PATH=str(root), STRATO_STATE=str(state))
        for name in ("agy", "tmux"):
            tool = root / name
            tool.write_text(TOOL)
            tool.chmod(0o700)
        (root / point).touch()
        os.mkfifo(root / "block")
        os.mkfifo(root / "notify")
        note = os.open(root / "notify", os.O_RDWR | os.O_NONBLOCK)

        def cli(*args, code=0):
            p = subprocess.run([binary, *args, "--json"], env=env, cwd=root, stdin=subprocess.DEVNULL,
                               capture_output=True, timeout=5)
            assert p.returncode == code and not p.stderr, (point, args, p)
            return json.loads(p.stdout)

        cmd = [binary, "run", "--json", "--provider", "gemini", "-w", SESSION, "--", "synthetic"]
        try:
            with subprocess.Popen(cmd, env=env, cwd=root, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
                try:
                    assert select.select([note], [], [], 12)[0] and os.read(note, 1) == b"x", point
                    job, = (state / "jobs").iterdir()
                    if point == "waiting":
                        # Allow the fourth capture to return. The next wait lasts two seconds.
                        time.sleep(0.05)
                        other = job / "other.tmp"
                        other.touch()
                        other.replace(job / "other")
                        time.sleep(0.05)
                        assert (root / "reads").read_bytes() == b"xxxx"
                    start = time.monotonic()
                    requested = cli("cancel", job.name)
                    assert requested.get("cancel_requested") is True
                    out, err = process.communicate(timeout=10)
                    elapsed = (time.monotonic() - start) * 1000
                finally:
                    if process.poll() is None:
                        process.kill()
        finally:
            os.close(note)
        assert not err and out, (point, err)
        saved = json.loads(out)
        assert saved == cli("status", job.name)
        before = point == "before"
        assert saved["state"] == ("cancelled" if before else "unknown"), (point, saved)
        assert saved["exit"] == (130 if before else None)
        assert process.returncode == (130 if before else 125)
        if before:
            assert not (root / "entered").exists()
        else:
            assert (root / "entered").read_bytes() == b"x"
            assert saved["remote_id"] == SESSION
            assert cli("wait", job.name, code=125) == saved
            assert cli("result", job.name, code=125) == saved
            assert "terminal_reopened" not in saved
        for name in ("stdout", "stderr", "receipt.json"):
            assert not (job / name).exists()
        report = cli("health")
        assert report["overall"]["cancelled"] == int(before)
        assert report["overall"]["unknown"] == int(not before)
        if before:
            return "before_submission", elapsed
        reason = report["recent_failures"][0].get("reason")
        assert report["reason_counts"][reason] == 1
        # A later matching receipt still determines the actual program result.
        # Even exit 130 is a program failure here, distinct from the local request.
        if point == "capture":
            digest = sha256(b"").hexdigest()
            packet = dict(job=job.name, exit=130, stdout="", stderr="", stdout_dropped=0, stderr_dropped=0,
                          stdout_sha256=digest, stderr_sha256=digest)
            path = root / "receipt.json"
            path.write_text(json.dumps(packet))
            confirmed = cli("collect", job.name, path, code=130)
            assert confirmed["state"] == "failed" and confirmed["exit"] == 130 and confirmed["manual"]
            assert "message" not in confirmed
            assert cli("health")["overall"]["unknown"] == 0
        return reason, elapsed


if __name__ == "__main__":
    exe = Path(sys.argv[1]).resolve(strict=True)
    for stage in ("before", "entering", "capture", "waiting"):
        why, _ = sample(exe, stage)
        assert why == ("before_submission" if stage == "before" else "wait_cancelled"), (stage, why)
