"""Compare the Gemini paste and Raft shell argument on two trusted POSIX builds.

Run terminal_cost.py BASELINE CANDIDATE with v0.3.5 first. Local stand-ins
execute the generated command via /bin/sh. Count only that command's bytes,
excluding tmux, Raft and receipt framing. Job IDs are fixed-width hex.

With v0.3.10 first, append --viewport to compare terminal dimensions.
Cell counts describe terminal size. Measure CPU, memory and network use separately.
With v0.3.11 first, append --receipts to count both the command and reply.
Append --compact to compare initial and final sizes with v0.3.12.
Use --ordinary with v0.3.16 first to check short and full replies at typical limits.
Use --reuse with v0.3.18 first to check replies that scroll the paste off the screen.
Use --wake with v0.3.15 first to measure collection after an idle update.
Use --startup with v0.3.18 first to measure activation after an idle update.
Use --redraw with v0.3.19 first to size a redraw with short or full stderr.
Use --pastes with v0.3.26 first to check the initial view of a large folded paste.
Use --cpu-limit with v0.3.32 first to compare clients with a finite CPU budget.
"""
from base64 import b64encode
from hashlib import shake_256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time


SESSION = "1638d27f-21fe-49b3-89ce-ec8fa85aed61"
BOX = "build:" + "ab" * 16
# Match the small-script Gemini test, including empty and shell-sensitive args.
SCRIPT = b"exec 'argv probe' \"$@\"\n"
ARGS = ["23", "", "two words", "$HOME", "$(echo hi)", "*", "'quoted'", "a\nb", "--"]
PROBE = r"""#!/bin/sh
set -eu
if IFS= read -r line; then exit 91; fi
printf '%s\000' "$@" >> arguments
if [ -f sample.out ]; then
    /bin/cat sample.out
    /bin/cat sample.err >&2
    exit "$1"
fi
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
                if [ -f announce ]; then printf %s "$9" >settings; fi
                printf '%s %s\n' "${4-}" "${6-}" >dimensions
                printf 'remote workspace\n' >pane ;;
            resize-window)
                [ ! -f resized ] && [ "$2" = '-x' ] && [ "$4" = '-y' ] || exit 1
                printf '%s %s\n' "$3" "$5" >resized ;;
            display-message) printf 'stratopass idle @SESSION@\n' ;;
            set-hook) : ;;
            capture-pane)
                if [ -f opening ] && [ ! -f ready ]; then
                    printf x >>pending
                    if [ "$(/bin/cat pending)" = xxxxx ]; then python3 -IS announce; fi
                    printf 'Loading conversation\n'
                    exit 0
                fi
                if [ -f done ] && [ -f announce ] && [ ! -f ready ]; then
                    printf x >>pending
                    if [ "$(/bin/cat pending)" = xxxx ]; then python3 -IS announce; fi
                    printf 'working\n0\n'
                    exit 0
                fi
                if [ -f viewport ]; then
                    if [ -f resized ]; then
                        read -r cols height <resized
                    else
                        read -r cols height <dimensions
                    fi
                    /usr/bin/tail -c "$(( (cols-16)*(height-20) ))" pane
                else
                    /bin/cat pane
                fi
                if [ "${4-}" = ';' ]; then printf '0\n'; fi ;;
            load-buffer) /bin/cat >wire ;;
            paste-buffer)
                if [ -f folded ]; then
                    count=$(/usr/bin/wc -c <wire)
                    printf '! [Pasted text #1 %d chars]\nactivated bash mode\n' "$count" >pane
                else
                    printf '! %s\nactivated bash mode\n' "$(/bin/cat wire)" >pane
                fi ;;
            send-keys)
                case "$2" in
                    -l)
                        [ "$3" = '!' ]
                        if [ -f opening ]; then
                            python3 -IS -c 'import time; print(time.monotonic())' >activated
                        fi
                        printf '!\nactivated bash mode\n' >pane ;;
                    Enter)
                        : >pane
                        if [ -f viewport ]; then
                            /bin/cat wire >pane
                            printf '\n' >>pane
                        fi
                        dispatch >>pane
                        : >done ;;
                    *) exit 1 ;;
                esac ;;
            kill-server) : ;;
            *) exit 1 ;;
        esac ;;
    *) exit 1 ;;
esac
""".replace("@SESSION@", SESSION)


ANNOUNCE = r"""
import json, subprocess, time
from pathlib import Path
command = json.loads(Path("settings").read_bytes())["title"]["command"]
metadata = dict(agent_state="idle", pending_input_count=0, conversation_id="@SESSION@")
Path("ready").write_text(str(time.monotonic()))
title = subprocess.check_output(["/bin/sh", "-c", command], input=json.dumps(metadata).encode(), timeout=3)
assert title.strip() == b"stratopass idle @SESSION@"
""".replace("@SESSION@", SESSION)


def sample(binary, provider, workspace, args, tail, *, viewport=False, streams=None, wake=False,
           startup=False, folded=False):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        state = root / "state"
        env = dict(HOME=str(root), PATH=str(root), STRATO_STATE=str(state))
        (root / "python3").symlink_to(sys.executable)
        if startup:
            (root / "opening").touch()
        if wake or startup:
            (root / "announce").write_text(ANNOUNCE)
        if viewport:
            (root / "viewport").touch()
        if folded:
            (root / "folded").touch()
        if streams is not None:
            (root / "sample.out").write_bytes(streams[0])
            (root / "sample.err").write_bytes(streams[1])
        tools = TOOLS.replace("1.6.4", "1.6.7") if viewport else TOOLS
        for name in ("agy", "tmux", "raft", "argv probe"):
            path = root / name
            path.write_text(PROBE if name == "argv probe" else tools)
            path.chmod(0o700)

        direct = subprocess.run(["/bin/sh", "-c", SCRIPT, "stratopass", *args], cwd=root, env=env,
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=3)
        observed = root / "arguments"
        arguments = observed.read_bytes()
        observed.unlink()
        cmd = [binary, "run", "--json", "--provider", provider, "-w", workspace,
               "--tail", str(tail), "--script", "-", "--", *args]
        result = subprocess.run(cmd, cwd=root, env=env, input=SCRIPT, capture_output=True, timeout=15)
        finished = time.monotonic()
        report = json.loads(result.stdout)
        job, = (state / "jobs").iterdir()
        if (direct.returncode != 23 or result.returncode != 23 or result.stderr or
                report["provider"] != provider or report["state"] != "failed" or report["exit"] != 23 or
                report["id"] != job.name or observed.read_bytes() != arguments or
                (streams is not None and streams != (direct.stdout, direct.stderr))):
            raise ValueError("terminal execution mismatch")
        for key, data in (("stdout", direct.stdout), ("stderr", direct.stderr)):
            if ((job / key).read_bytes() != data[-tail:] or
                    report[key + "_dropped"] != max(0, len(data) - tail)):
                raise ValueError("terminal receipt mismatch")
        wire = (root / "wire").read_bytes()
        if not 0 < len(wire) < 128 * 1024 or not all(32 <= c <= 126 for c in wire):
            raise ValueError("invalid terminal command")
        if startup:
            assert (root / "pending").read_bytes() == b"xxxxx"
            delay = float((root / "activated").read_text()) - float((root / "ready").read_text())
            return dict(loading_reads=5, activation_ms=round(delay * 1000, 3))
        if wake:
            assert (root / "pending").read_bytes() == b"xxxx"
            ready = float((root / "ready").read_text())
            return dict(empty_reads=4, collection_ms=round((finished - ready) * 1000, 3))
        if viewport:
            columns, rows = map(int, (root / "dimensions").read_text().split())
            resized = root / "resized"
            width, height = columns, rows
            if resized.exists():
                width, height = map(int, resized.read_text().split())
                if width <= columns or report.get("terminal_resized") is not True:
                    raise ValueError("unexpected terminal resize")
            # The reply may scroll the verified command off the screen.
            # A redraw fits the paste, a full stdout tail and all encoded stderr.
            pane = (root / "pane").read_bytes()
            if not pane.startswith(wire + b"\n"):
                raise ValueError("missing command echo")
            capture = tail if resized.exists() else min(tail, max(len(direct.stdout), len(direct.stderr)))
            required = 512 + 8 * ((capture + 2) // 3)
            if resized.exists():
                reply = json.loads(pane[len(wire) + 1:])
                err = reply["stderr_zlib"] if "stderr_zlib" in reply else reply["stderr"]
                required = len(wire) + 512 + 4 * ((tail + 2) // 3) + len(err)
            if ((not folded and (columns - 16) * (rows - 20) < len(wire)) or
                    (width - 16) * (height - 20) < max(required, len(pane) - len(wire) - 1)):
                raise ValueError("undersized terminal")
            return dict(columns=columns, rows=rows, cells=columns * rows, paste_bytes=len(wire),
                        final_columns=width, final_cells=width * height)
        if streams is not None:
            reply = (root / "pane").read_bytes()
            packet = json.loads(reply)
            return dict(command_bytes=len(wire), reply_bytes=len(reply), total_bytes=len(wire) + len(reply),
                        compressed=[k for k in ("stdout", "stderr") if k + "_zlib" in packet])
        return len(wire)


# Later Gemini commands also save their receipt on the VM for recovery.
GROWTH = 640


def same_command(old, new):
    """Check the bounded growth and return the sample with the old length."""
    if not 0 <= new["paste_bytes"] - old["paste_bytes"] <= GROWTH:
        raise ValueError("different command bytes")
    return dict(new, paste_bytes=old["paste_bytes"])


def receipts(builds):
    reference = (Path(__file__).resolve().parents[1] / "docs" / "reference.md").read_bytes()
    noise = shake_256(b"terminal-incompressible").digest(44500 + 64)
    log = b"".join(f"src/module_{i}.cpp:42: warning: unused parameter 'path'\n".encode()
                   for i in range(1000))
    report = {}
    for name, tail, streams, expected in (
            ("default", 4096, (log, b""), []),
            ("short", 44500, (b"ok\n", b""), []),
            ("reference", 44500, (reference, b""), ["stdout"]),
            ("build_log", 44500, (log, log[::-1]), ["stdout", "stderr"]),
            ("mixed", 44500, (noise, log), ["stderr"]),
            ("binary", 44500, (noise, noise[::-1]), [])):
        old, new = (sample(path, "gemini", SESSION, ARGS, tail, streams=streams) for path in builds)
        if old["compressed"] or new["compressed"] != expected:
            raise ValueError("unexpected stream encoding")
        saved = old["total_bytes"] - new["total_bytes"]
        if ((expected and saved <= 0) or (not expected and old["reply_bytes"] != new["reply_bytes"]) or
                (name == "default" and not -GROWTH <= saved <= 0) or saved < -256 - GROWTH):
            raise ValueError("command and reply size regression")
        report[name] = dict(v0311=old, candidate=new, saved_bytes=saved)
    return report


def compact(builds, mode):
    # Check both ends of the normal-size range and a redraw. Compare the
    # exact same command and output, including replies that cannot compress.
    noise = shake_256(b"both streams").digest(2 * 44500)
    report = {}
    full_streams = (("normal", 4096, 4096, ARGS), ("retained", 4500, 4500, ARGS))
    long_arg = b64encode(shake_256(b"paste").digest(8192)).decode("ascii")
    if mode == "--ordinary":
        cases = (("small", 4096, 512, ARGS), ("boundary", 4500, 1024, ARGS), *full_streams)
    elif mode == "--reuse":
        cases = (
            ("typical", 4500, 1024, ARGS),
            ("script", 1750, 1750, [*ARGS, long_arg]),
            ("large_limit", 44500, 4096, ARGS),
            ("long_paste", 44500, 4096, [*ARGS, long_arg]),
            ("redraw", 44500, 44500, [*ARGS, long_arg]))
    else:
        cases = (
            ("short", 7, 7, ARGS),
            ("brief", 512, 512, ARGS),
            *full_streams,
            ("large_limit", 44500, 7, ARGS),
            ("redraw", 44500, 44500, ARGS),
            ("long_paste", 44500, 7, [*ARGS, long_arg]),
            ("scrollback", 1048576, 7, ARGS))
    for name, tail, size, args in cases:
        streams = noise[:size], noise[-size:]
        old, new = (sample(path, "gemini", SESSION, args, tail, viewport=True, streams=streams)
                    for path in builds)
        comparable = same_command(old, new)
        if (new["cells"] > old["cells"] or
                new["final_cells"] > old["final_cells"] or new["rows"] < 40 or new["columns"] < 160):
            raise ValueError("unexpected pane dimensions for " + name)
        if (mode != "--compact" or name in ("short", "brief", "large_limit")) and new["cells"] >= old["cells"]:
            raise ValueError("expected a smaller initial pane for " + name)
        if (new["cells"] < new["final_cells"]) != (name in ("normal", "retained", "redraw")):
            raise ValueError("unexpected redraw for " + name)
        if mode == "--reuse":
            if name == "redraw" and new["final_cells"] != old["final_cells"]:
                raise ValueError("changed redraw capacity")
            capacity = (new["columns"] - 16) * (new["rows"] - 20)
            if new["paste_bytes"] + 8 * ((size + 2) // 3) <= capacity:
                raise ValueError("probe does not scroll the command")
        if name == "scrollback" and comparable != old:
            raise ValueError("the widest view must retain its full scrollback capacity")
        report[name] = dict(baseline=old, candidate=new, tail=tail, stream_bytes=size)
    return report


def redraw(builds):
    tail = 44000
    out = shake_256(b"redraw stdout").digest(tail + 300)
    report = {}
    for name, size in (("empty", 0), ("diagnostic", 375), ("both", tail + 500)):
        streams = out, shake_256(b"redraw stderr").digest(size)
        old, new = (sample(path, "gemini", SESSION, ARGS, tail, viewport=True, streams=streams)
                    for path in builds)
        comparable = same_command(old, new)
        for key in ("columns", "rows"):
            if old[key] != new[key]:
                raise ValueError("initial view changed for " + name)
        if new["final_cells"] <= new["cells"]:
            raise ValueError("missing redraw for " + name)
        if name == "both":
            if comparable != old:
                raise ValueError("full streams lost redraw capacity")
        elif new["final_cells"] * 4 > old["final_cells"] * 3:
            raise ValueError("expected a smaller redraw for " + name)
        report[name] = dict(baseline=old, candidate=new, tail=tail, stderr_bytes=size)
    return report


def pastes(builds):
    # A folded prompt still has to carry the exact byte count. Shell probes
    # verify all arguments, including the one that scrolled off the screen.
    arg = b64encode(shake_256(b"large terminal input").digest(72 * 1024)).decode("ascii")
    report = {}
    for name, tail, size in (("short", 512, 320), ("ordinary", 4096, 4096),
                             ("redraw", 44000, 44000), ("scrollback", 1048576, 320)):
        streams = (shake_256(b"out").digest(size), shake_256(b"err").digest(size))
        old, new = (sample(cli, "gemini", SESSION, [*ARGS, arg], tail, viewport=True,
                           streams=streams, folded=True) for cli in builds)
        comparable = same_command(old, new)
        if old["paste_bytes"] < 90000:
            raise ValueError("different command bytes")
        if name == "scrollback":
            if comparable != old:
                raise ValueError("changed the widest view")
        elif new["cells"] * 6 > old["cells"]:
            raise ValueError("large paste kept a wide starting view")
        if (new["final_cells"] > new["cells"]) != (name == "redraw"):
            raise ValueError("unexpected redraw")
        if name == "redraw" and new["final_cells"] != old["final_cells"]:
            raise ValueError("lost room to redraw both streams")
        report[name] = dict(baseline=old, candidate=new, tail=tail)
    return report


def constrained(builds):
    # Match a parent that caps the CPU time of each local process. Do not
    # change either hard limits or the remote program's timeout.
    import resource

    soft, hard = resource.getrlimit(resource.RLIMIT_CPU)
    budget = 5 if soft == resource.RLIM_INFINITY else min(5, soft)
    resource.setrlimit(resource.RLIMIT_CPU, (budget, hard))
    arg = b64encode(shake_256(b"large input").digest(72 * 1024)).decode("ascii")
    cases = (("short", 44000, 512, False), ("both", 44000, 44000, False),
             ("folded", 4096, 4096, True), ("folded_large", 44000, 44000, True),
             ("scrollback", 1048576, 512, False))
    report = {}
    for name, tail, size, folded in cases:
        args = [*ARGS, arg] if folded else ARGS
        streams = (shake_256(b"out").digest(size), shake_256(b"err").digest(size))
        old, new = (sample(cli, "gemini", SESSION, args, tail, viewport=True,
                           streams=streams, folded=folded) for cli in builds)
        comparable = same_command(old, new)
        if name == "scrollback":
            if comparable != old:
                raise ValueError("lost scrollback capacity")
        elif new["cells"] * 2 >= old["cells"]:
            raise ValueError("expected a smaller initial terminal for " + name)
        if (new["cells"] != new["final_cells"]) != (size > 1024):
            raise ValueError("unexpected redraw for " + name)
        if name in ("both", "folded_large") and new["final_cells"] != old["final_cells"]:
            raise ValueError("lost redraw capacity")
        report[name] = dict(baseline=old, candidate=new, tail=tail, stream_bytes=size)
    return report


def main():
    modes = ("--viewport", "--receipts", "--compact", "--ordinary", "--reuse", "--wake",
             "--startup", "--redraw", "--pastes", "--cpu-limit")
    if len(sys.argv) not in (3, 4) or (len(sys.argv) == 4 and sys.argv[3] not in modes):
        raise SystemExit("usage: terminal_cost.py BASELINE CANDIDATE [" + " | ".join(modes) + "]")
    builds = [Path(arg).resolve(strict=True) for arg in sys.argv[1:3]]
    if builds[0].samefile(builds[1]):
        raise SystemExit("terminal benchmark requires distinct builds")
    if sys.argv[3:] == ["--cpu-limit"]:
        print(json.dumps(constrained(builds), separators=(",", ":")))
        return
    if sys.argv[3:] == ["--pastes"]:
        print(json.dumps(pastes(builds), separators=(",", ":")))
        return
    if sys.argv[3:] == ["--redraw"]:
        print(json.dumps(redraw(builds), separators=(",", ":")))
        return
    if sys.argv[3:] == ["--startup"]:
        old, new = (sample(path, "gemini", SESSION, ARGS, 7, startup=True) for path in builds)
        print(json.dumps(dict(v0318=old, candidate=new), separators=(",", ":")))
        return
    if sys.argv[3:] == ["--wake"]:
        old, new = (sample(path, "gemini", SESSION, ARGS, 7, wake=True) for path in builds)
        print(json.dumps(dict(v0315=old, candidate=new), separators=(",", ":")))
        return
    if sys.argv[3:] in (["--compact"], ["--ordinary"], ["--reuse"]):
        print(json.dumps(compact(builds, sys.argv[3]), separators=(",", ":")))
        return
    if sys.argv[3:] == ["--receipts"]:
        print(json.dumps(receipts(builds), separators=(",", ":")))
        return
    # Stay above the historical 2048-byte switch even after input compression.
    large = b64encode(shake_256(b"stratopass-terminal").digest(3072)).decode("ascii")
    report = {}
    if sys.argv[3:]:
        long_arg = b64encode(shake_256(b"long-paste").digest(8192)).decode("ascii")
        for name, args, tail in (("short", ARGS, 7), ("medium", [*ARGS, large], 8192),
                                 ("short_reply", ARGS, 44500),
                                 ("large_tail", [*ARGS, long_arg, "z" * 44500], 44500)):
            # Keep the redraw path covered even if repetitive output is compressed.
            streams = (shake_256(b"viewport").digest(tail), b"") if name == "large_tail" else None
            old, new = (sample(path, "gemini", SESSION, args, tail, viewport=True, streams=streams)
                        for path in builds)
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
