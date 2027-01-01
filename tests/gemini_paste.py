"""Large pastes must be checked in the original session before a single Enter."""
from hashlib import sha256, shake_256
import json
from pathlib import Path
import subprocess
import sys
import tempfile

cli = Path(sys.argv[1]).resolve()
session = "1638d27f-21fe-49b3-89ce-ec8fa85aed61"
script = (b"#" + shake_256(b"large script").hexdigest(54000).encode() +
          b"\nfrom pathlib import Path\nfrom hashlib import sha256\n"
          b"print(sha256(Path(__file__).read_bytes()).hexdigest())\n")

tools = r"""#!/bin/sh
set -eu
cd "$HOME"
mode=$(/bin/cat mode)
case "$0" in
    *agy)
        [ "$1" = --version ]
        if [ "$mode" = legacy ]; then echo 1.6.4; else echo 1.6.7; fi
        exit ;;
esac
shift 5
case "$1" in
    new-session) printf '%s %s\n' "$4" "$6" >initial; echo 'Ready remote workspace' >pane ;;
    display-message)
        if [ "$mode" = switched ] && [ -f wide ]; then
            echo 'stratopass idle a638d27f-21fe-49b3-89ce-ec8fa85aed61'
        else
            echo 'stratopass idle @session@'
        fi ;;
    capture-pane)
        /bin/cat pane
        if [ "$#" -gt 3 ]; then echo 0; fi ;;
    send-keys)
        case "$2" in
            -l) [ "$3" = '!' ]; echo 'activated bash mode' >pane ;;
            Enter)
                printf x >>entered
                if [ "$mode" = rejected ] || [ "$mode" = stale ]; then
                    if [ "$mode" = stale ]; then /bin/sh -c "$(/bin/cat wire)" >reply; fi
                    /usr/bin/tail -c 4096 wire >pane
                    printf '\n  ⎿  sending command to remote terminal: failed_precondition: test\n' >>pane
                else
                    /bin/sh -c "$(/bin/cat wire)" >pane
                fi ;;
            *) exit 1 ;;
        esac ;;
    load-buffer) printf x >>loaded; /bin/cat >wire ;;
    paste-buffer)
        printf x >>pasted
        case "$mode" in
            literal|switched) printf 'clipped input\nactivated bash mode\n' >pane ;;
            legacy) printf '! %s\nactivated bash mode\n' "$(/bin/cat wire)" >pane ;;
            *)
                count=$(/usr/bin/wc -c <wire)
                if [ "$mode" = wrong ]; then count=99; fi
                printf '! [Pasted text #1 %d chars]\nactivated bash mode\n' "$count" >pane ;;
        esac ;;
    resize-window)
        [ ! -f wide ]
        printf '%s %s\n' "$3" "$5" >wide
        if [ -f entered ]; then
            if [ "$mode" = rejected ]; then
                printf '● ! %s\n  ⎿  sending command to remote terminal: failed_precondition: test\n' "$(/bin/cat wire)" >pane
            else
                # An older command shares the suffix. Its error cannot reject this job.
                [ "$mode" = stale ]
                printf '● ! old' >pane
                /usr/bin/tail -c 4096 wire >>pane
                printf '\n  ⎿  sending command to remote terminal: failed_precondition: test\n' >>pane
                /bin/cat reply >>pane
            fi
        elif [ "$mode" != wrong ]; then
            printf '! %s\nactivated bash mode\n' "$(/bin/cat wire)" >pane
        fi ;;
    set-hook|kill-server) : ;;
    *) exit 1 ;;
esac
""".replace("@session@", session)


def capacity(path):
    width, height = map(int, path.read_text().split())
    return (width - 16) * (height - 20)


for mode in ("folded", "literal", "legacy", "wrong", "switched", "rejected", "stale"):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        env = dict(HOME=str(root), PATH=str(root), STRATO_STATE=str(root / "state"))
        (root / "python3").symlink_to(sys.executable)
        (root / "mode").write_text(mode)
        for name in ("agy", "tmux"):
            path = root / name
            path.write_text(tools)
            path.chmod(0o700)
        cmd = [cli, "run", "--provider", "gemini", "-w", session, "--tail", "512", "--python", "-"]
        p = subprocess.run(cmd, input=script, cwd=root, env=env, timeout=16, capture_output=True)
        job = json.loads(next((root / "state").glob("jobs/*/meta.json")).read_bytes())
        assert (root / "loaded").read_bytes() == (root / "pasted").read_bytes() == b"x"
        size = (root / "wire").stat().st_size
        assert (capacity(root / "initial") >= size) == (mode == "legacy"), mode
        wide = root / "wide"
        assert wide.exists() == (mode not in ("folded", "legacy")), mode
        if wide.exists():
            assert capacity(wide) >= size
        if mode in ("wrong", "switched"):
            assert p.returncode == 125 and job["state"] == "blocked" and job["exit"] is None
            assert not (root / "entered").exists()
            continue
        assert (root / "entered").read_bytes() == b"x"
        if mode == "rejected":
            assert p.returncode == 125 and job["state"] == "unknown"
            assert "failed a precondition" in job["message"]
        else:
            assert p.returncode == 0 and job["state"] == "done" and not p.stderr, mode
            assert p.stdout == sha256(script).hexdigest().encode() + b"\n"
