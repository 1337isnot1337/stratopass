"""Compare the Gemini paste and Raft shell argument on two trusted POSIX builds.

Run terminal_cost.py BASELINE CANDIDATE with v0.3.5 first. Local stand-ins
execute the generated command via /bin/sh. Count only that command's bytes,
excluding tmux, Raft and receipt framing. Job IDs are fixed-width hex.

With v0.3.10 first, append --viewport to compare terminal dimensions.
These are cell counts, not estimates of memory, network traffic or CPU.
"""
from base64 import b64encode
from hashlib import shake_256
import json
from pathlib import Path
import subprocess
import sys
import tempfile


SESSION = "1638d27f-21fe-49b3-89ce-ec8fa85aed61"
BOX = "build:" + "ab" * 16
# Match the small-script Gemini test, including empty and shell-sensitive args.
SCRIPT = b"exec 'argv probe' \"$@\"\n"
ARGS = ["23", "", "two words", "$HOME", "$(echo hi)", "*", "'quoted'", "a\nb", "--"]
PROBE = r"""#!/bin/sh
set -eu
if IFS= read -r line; then exit 91; fi
printf '%s\000' "$@" >> arguments
printf '%s\000' "$@"
printf 'diagnostic\000\377\033[2m\r' >&2
exit "$1"
"""

# Shell builtins keep the simulated terminal cheap. Only the stand-ins,
# the probe and Python are on PATH. The wrapper alone should see the pipe.
TOOLS = r"""#!/bin/sh
set -eu
cd "$HOME"
dispatch() {
    printf 'wrapper only\n' | /bin/sh -c "$(/bin/cat wire)"
}
case "$0" in
    *agy) [ "$1" = --version ]; printf '1.6.4\n' ;;
    *raft)
        if [ "$1" = info ]; then
            printf '{"box":"%s","provider":"cloudssh","phase":"ready","health":{"status":"reachable"}}\n' "$2"
        else
            [ "$#:$1:$3:$4:$5" = '6:exec:--:sh:-c' ]
            printf %s "$6" >wire
            dispatch
        fi ;;
    *tmux)
        shift 5
        case "$1" in
            new-session)
                printf '%s %s\n' "${4-}" "${6-}" >dimensions
                printf 'remote workspace\n' >pane ;;
            resize-window)
                [ ! -f resized ] && [ "$2" = '-x' ] && [ "$4" = '-y' ] || exit 1
                printf '%s %s\n' "$3" "$5" >resized ;;
            display-message) printf 'stratopass idle @SESSION@\n' ;;
            set-hook) : ;;
            capture-pane)
                if [ -f done ] && [ ! -f resized ] && [ -f viewport ]; then
                    read -r cols height <dimensions
                    /usr/bin/tail -c "$(( (cols-16)*(height-20) ))" pane
                else
                    /bin/cat pane
                fi
                if [ "${4-}" = ';' ]; then printf '0\n'; fi ;;
            load-buffer) /bin/cat >wire ;;
            paste-buffer) printf '! %s\nactivated bash mode\n' "$(/bin/cat wire)" >pane ;;
            send-keys)
                case "$2" in
                    -l) [ "$3" = '!' ]; printf '!\nactivated bash mode\n' >pane ;;
                    Enter) dispatch >pane; : >done ;;
                    *) exit 1 ;;
                esac ;;
            kill-server) : ;;
            *) exit 1 ;;
        esac ;;
    *) exit 1 ;;
esac
""".replace("@SESSION@", SESSION)


def sample(binary, provider, workspace, args, tail, *, viewport=False):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        state = root / "state"
        env = dict(HOME=str(root), PATH=str(root), STRATO_STATE=str(state))
        (root / "python3").symlink_to(sys.executable)
        if viewport:
            (root / "viewport").touch()
        tools = TOOLS.replace("1.6.4", "1.6.7") if viewport else TOOLS
        for name in ("agy", "tmux", "raft", "argv probe"):
            path = root / name
            path.write_text(PROBE if name == "argv probe" else tools)
            path.chmod(0o700)

        direct = subprocess.run(["/bin/sh", "-c", SCRIPT, "stratopass", *args], cwd=root, env=env,
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=3)
        observed = root / "arguments"
        observed.unlink()
        cmd = [binary, "run", "--json", "--provider", provider, "-w", workspace,
               "--tail", str(tail), "--script", "-", "--", *args]
        result = subprocess.run(cmd, cwd=root, env=env, input=SCRIPT, capture_output=True, timeout=15)
        report = json.loads(result.stdout)
        job, = (state / "jobs").iterdir()
        if (direct.returncode != 23 or result.returncode != 23 or result.stderr or
                report["provider"] != provider or report["state"] != "failed" or report["exit"] != 23 or
                report["id"] != job.name or observed.read_bytes() != direct.stdout):
            raise ValueError("terminal execution mismatch")
        for key, data in (("stdout", direct.stdout), ("stderr", direct.stderr)):
            if ((job / key).read_bytes() != data[-tail:] or
                    report[key + "_dropped"] != max(0, len(data) - tail)):
                raise ValueError("terminal receipt mismatch")
        wire = (root / "wire").read_bytes()
        if not 0 < len(wire) < 128 * 1024 or not all(32 <= c <= 126 for c in wire):
            raise ValueError("invalid terminal command")
        if viewport:
            columns, rows = map(int, (root / "dimensions").read_text().split())
            resized = root / "resized"
            width, height = columns, rows
            if resized.exists():
                width, height = map(int, resized.read_text().split())
                if width <= columns or report.get("terminal_resized") is not True:
                    raise ValueError("unexpected terminal resize")
            # The initial screen must fit the command. A redraw must
            # fit both full tails even when only one stream was large.
            capture = tail if resized.exists() else min(tail, max(len(direct.stdout), len(direct.stderr)))
            required = len(wire) + 512 + 8 * ((capture + 2) // 3)
            if ((columns - 16) * (rows - 20) < len(wire) or
                    (width - 16) * (height - 20) < required):
                raise ValueError("undersized terminal")
            return dict(columns=columns, rows=rows, cells=columns * rows, paste_bytes=len(wire),
                        final_columns=width, final_cells=width * height)
        return len(wire)


def main():
    if len(sys.argv) < 3 or sys.argv[3:] not in ([], ["--viewport"]):
        raise SystemExit("usage: terminal_cost.py BASELINE CANDIDATE [--viewport]")
    builds = [Path(arg).resolve(strict=True) for arg in sys.argv[1:3]]
    if builds[0].samefile(builds[1]):
        raise SystemExit("terminal benchmark requires distinct builds")
    # Stay above the historical 2048-byte switch even after input compression.
    large = b64encode(shake_256(b"stratopass-terminal").digest(3072)).decode("ascii")
    report = {}
    if sys.argv[3:]:
        long_arg = b64encode(shake_256(b"long-paste").digest(8192)).decode("ascii")
        for name, args, tail in (("short", ARGS, 7), ("medium", [*ARGS, large], 8192),
                                 ("short_reply", ARGS, 44500),
                                 ("large_tail", [*ARGS, long_arg, "z" * 44500], 44500)):
            old, new = (sample(path, "gemini", SESSION, args, tail, viewport=True) for path in builds)
            if (new["cells"] > old["cells"] or new["final_cells"] > old["final_cells"] or
                    (name == "short_reply" and not new["cells"] == new["final_cells"] < old["cells"]) or
                    (name == "large_tail" and not new["cells"] < new["final_cells"] < old["cells"])):
                raise ValueError("terminal size regression")
            report[name] = dict(v0310=old, candidate=new, tail=tail)
        print(json.dumps(report, separators=(",", ":")))
        return
    for provider, workspace in (("gemini", SESSION), ("raft", BOX)):
        cases = report[provider] = {}
        for name, args, tail in (("small_script", ARGS, 7), ("argv_4k", [*ARGS, large], 8192)):
            old, new = (sample(path, provider, workspace, args, tail) for path in builds)
            cases[name] = dict(baseline_bytes=old, candidate_bytes=new, saved_bytes=old - new)
    print(json.dumps(report, separators=(",", ":")))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except subprocess.TimeoutExpired:
        raise SystemExit("terminal benchmark timed out") from None
    except Exception:
        # Keep child output, command strings and machine paths private.
        raise SystemExit("terminal benchmark failed") from None
