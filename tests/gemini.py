"""Offline Gemini CLI checks with a scripted terminal and a real packet round trip."""
import base64
from hashlib import shake_256
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


cli = Path(sys.argv[1]).resolve()
fresh_id = "1638d27f-21fe-49b3-89ce-ec8fa85aed61"
fake = f"fresh_id = {fresh_id!r}\n" + r'''
import json, os, sys
from pathlib import Path

root = Path(__file__).parent
mode = (root / "mode").read_text()
args = sys.argv[1:]
assert "TMUX" not in os.environ and "GEMINI_API_KEY" not in os.environ
if Path(__file__).name == "agy":
    assert args == ["--version"]
    if mode == "upgrade":
        # Replace only the test's private copy. The title must still come
        # from the running worker, even if its old path now runs another CLI.
        new = root / "replacement"
        new.write_text("#!/bin/sh\nexit 99\n")
        new.chmod(0o700)
        new.replace(root / "running")
    (root / "version-checked").touch()
    print("1.6.3" if mode == "old" else "1.6.4")
    sys.exit()

assert args[:4] == ["-u", "-f", "/dev/null", "-S"]
socket_path = Path(args[4])
args = args[5:]
if args == ["capture-pane", "-p", "-J", ";", "display-message", "-p", "#{pane_dead}"]:
    # A failed read with no stdout also loses the status line.
    import atexit, io
    args = args[:3]
    sys.stdout = capture = io.StringIO()
    @atexit.register
    def emit():
        if capture.tell():
            state = "1" if mode == "retained" or mode.startswith("reopen-client") else "0"
            sys.__stdout__.write(capture.getvalue() + state + "\n")
trace = root / "trace"
calls = [json.loads(line) for line in trace.read_text().splitlines()]
with trace.open("a") as f:
    print(json.dumps(args), file=f)

starts = sum(c[0] == "new-session" for c in calls)
if args[0] == "new-session":
    if starts:
        assert starts == 1 and mode.startswith("reopen-") and args == calls[0]
        assert ["send-keys", "Enter"] in calls
        (root / "reopened").touch()
        if mode == "reopen-client-failed":
            print("private-terminal-canary", file=sys.stderr)
            sys.exit(1)
    import shlex, subprocess
    settings = json.loads(args[args.index("--settings") + 1])
    assert settings["title"]["enabled"] and settings["title"]["type"] == "command"
    assert "runningLightSpeed" not in settings  # Older clients get just the title setting.
    command = settings["title"]["command"]
    callback = shlex.split(command)
    assert len(callback) == 4 and callback[0] == "exec" and Path(callback[1]).is_absolute()
    assert callback[2] == "--gemini-title"
    # The job owns one listener. A recovery client must reuse the exact
    # launch above, including the original listener's private directory.
    if not starts:
        assert callback[3] == str(socket_path.parent)
    session_id = args[-1] if "--resume" in args else fresh_id
    metadata = dict(agent_state="idle", conversation_id=session_id, email="private")
    if mode == "fresh-uninitialized":
        metadata["conversation_id"] = ""
    if mode == "fresh-null":
        metadata["conversation_id"] = None
    if mode == "fresh-absent":
        del metadata["conversation_id"]
    if mode == "fresh-short":
        metadata["conversation_id"] = fresh_id[:8]
    if mode == "fresh-malformed":
        metadata["conversation_id"] = fresh_id[:-1] + "g"
    if mode == "mismatch":
        metadata["conversation_id"] = "deadbeef" + args[-1][8:]
    if mode == "same-prefix":
        metadata["conversation_id"] = args[-1][:8] + "-9999-430a-8702-d2c2369e6521"
    if mode == "busy":
        metadata["agent_state"] = "working"
    if mode == "queued":
        metadata["pending_input_count"] = 1
    def update():
        return subprocess.check_output(["/bin/sh", "-c", command], input=json.dumps(metadata).encode(),
                                       env={"PATH": "/nonexistent"}, timeout=2)

    if mode in ("trust", "queued", "busy", "fresh-short"):
        # The receiver is optional. Only an idle title with a full ID wakes it.
        import select, socket
        address = socket_path.with_name("title")
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as inbox:
            inbox.bind(str(address))
            title = update()
            ready = select.select([inbox], [], [], 0)[0]
            assert bool(ready) == (mode == "trust")
            if ready:
                assert inbox.recv(128) == b"."
        address.unlink()
    else:
        title = update()
    assert b"private" not in title
    (root / "title").write_bytes(title)
elif args[:3] == ["capture-pane", "-p", "-J"]:
    screens = json.loads((root / "screens").read_text())
    index = sum(c[0] == "capture-pane" for c in calls)
    if mode == "title-wake" and index < 2:
        # A notification during loading cannot authorize a keypress.
        assert not any(c[0] == "send-keys" for c in calls)
        if not index:
            import socket
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sender:
                sender.sendto(b".", str(socket_path.with_name("title")))
    # Scripted history may remain visible after Enter, before the receipt appears.
    if index >= len(screens) and (root / "receipt").exists():
        text = (root / "receipt").read_text()
        if mode == "title-wake" and index == len(screens):
            # A signal is just a hint. It cannot stand in for a receipt.
            import socket
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sender:
                sender.sendto(b".", str(socket_path.with_name("title")))
            print("still running")
            sys.exit()
        if mode.startswith("reopen-") or mode in ("read-present", "read-ambiguous"):
            if starts == 1 and mode.startswith("reopen-client"):
                print("remote workspace")
                sys.exit()
            if starts == 1 or mode == "reopen-twice":
                if mode == "read-present":
                    socket_path.touch()
                if mode in ("read-ambiguous", "reopen-stale"):
                    import socket
                    with socket.socket(socket.AF_UNIX) as server:
                        server.bind(str(socket_path))
                    print("no server running on", socket_path, file=sys.stderr)
                else:
                    print("private-terminal-canary", file=sys.stderr)
                sys.exit(1)
            if mode == "reopen-loading" and index == len(screens) + 1:
                print("Loading conversation")
                sys.exit()
            print("remote workspace")
            if mode in ("reopen-late", "reopen-partial", "reopen-busy") and index == len(screens) + 1:
                if mode == "reopen-partial":
                    print(text.split(",", 1)[0])
                sys.exit()
            if mode == "reopen-trust":
                print("Do you trust this folder?")
            if mode == "reopen-conflict":
                print(text)
            if mode not in ("reopen-missing", "reopen-client-missing"):
                print(text)
            sys.exit()
        if mode.startswith("read-") and (index == len(screens) or mode == "read-lost"):
            if mode == "read-partial":
                print(text, end="")
            print("private-terminal-canary", file=sys.stderr)
            sys.exit(2 if mode == "read-error" else 1)
        if mode == "clipped-echo":
            # The first visible row can start halfway through an expression
            # above the result. Use the actual submitted wrapper as the echo.
            wire = (root / "buffer").read_text()
            cut = wire.rindex("]", 0, wire.index("r=dict(job="))
            print(wire[cut:])
            print(text, end="")
            sys.exit()
        if mode == "visible-conflict":
            # Two top-level claims remain ambiguous even if just one uses compact JSON.
            if index > len(screens):
                sys.exit(1)
            earlier = json.loads(text)
            earlier["exit"] = 23
            print(json.dumps(earlier))
            print(text, end="")
            sys.exit()
        if mode == "receipt-output":
            # tmux -J rejoins a soft wrap, even when the line exceeds the pane width.
            assert not args[3:] and index == len(screens)
            assert len(text) > int(calls[0][calls[0].index("-x") + 1])
            print("● ! " + (root / "buffer").read_text())
            print(text, end="")
            sys.exit()
        if mode.startswith("scrollback"):
            redraw = (root / "redraw").exists()
            if index >= len(screens) + (5 if redraw else 3):
                sys.exit(1)  # Bound polling if recovery fails.
            # agy hard wraps survive -J. Only a negative -S reaches above the pane.
            launch = calls[0]
            width = int(launch[launch.index("-x") + 1]) - 8
            height = int(launch[launch.index("-y") + 1])
            text = text.rstrip("\n")
            seen_history = any(c[0] == "capture-pane" and "-S" in c for c in calls)
            if mode == "scrollback-conflict":
                earlier = json.loads(text)
                earlier["exit"] = 23
                if not redraw:
                    # Two claims in one capture, with different JSON spacing.
                    text = json.dumps(earlier) + text
                elif not seen_history:
                    # Both packets have valid stream hashes. Only exit 23 is
                    # visible before paging, only exit 0 after the redraw.
                    text = json.dumps(earlier, separators=(",", ":"))
            if mode in ("scrollback-nested", "scrollback-history-only"):
                # The bytes are identical. Only the top-level packet counts,
                # and only when it crosses from history into the visible pane.
                example = '{"example":' + text + '}'
                text = example + text if mode == "scrollback-nested" else text + example
            rows = ["  │ " + text[i:i+width] + " │" for i in range(0, len(text), width)]
            assert len(rows) > height
            rows.extend(["!", "activated bash mode · esc to cancel"])
            history = 0
            if args[3:]:
                assert len(args) == 5 and args[3] == "-S" and int(args[4]) < 0
                history = -int(args[4])
                if mode in ("scrollback-missed", "scrollback-lost", "scrollback-partial",
                            "scrollback-changed", "scrollback-double") and (
                        not seen_history or mode == "scrollback-lost"):
                    if mode == "scrollback-partial":
                        print(text[:64])
                    sys.exit(1)
            # The footer changes between the first visible pane and the combined capture.
            if redraw and (history or seen_history):
                rows.append("remote workspace")
            print("\n".join(rows[-(height + history):]))
            sys.exit()
        print("previous reply has an unclosed brace {")
        # Emulate a terminal wrapping the receipt across indented lines.
        if mode in ("damaged", "tampered") and index > len(screens):
            sys.exit(1)
        if mode == "damaged":
            text = text.replace('"stdout":"', '"stdout":"\u200b')
        elif mode == "tampered":
            # Prepend three NUL bytes to stderr, preserving valid Base64 and the original digest.
            text = text.replace('"stderr":"', '"stderr":"AAAA', 1)
        if mode == "expand" and ["send-keys", "C-o"] not in calls:
            # A stale closing brace after a truncated row is not a complete claim.
            print(text[:80] + "... ctrl+o to expand\n}")
        else:
            # agy may insert a left border, non-breaking spaces and line breaks.
            print("  ⎿  " + " │\r\n  │\xa0".join(text[i:i+17] for i in range(0, len(text), 17)))
    else:
        if index >= len(screens):
            sys.exit(1)  # Stop a rejected handshake on the next poll.
        screen = screens[index]
        if (root / "buffer").exists():
            data = (root / "buffer").read_text()
            screen = screen.replace("$N", str(len(data))).replace("$COMMAND", data)
            screen = screen.replace("$WRAPPED", data.replace(" ", "\n    "))
        print(screen)
elif args == ["display-message", "-p", "#{pane_dead_signal}"]:
    assert starts == 1 and mode.startswith("reopen-client")
    print("9private-terminal-canary" if mode == "reopen-client-invalid" else "kill" if mode == "reopen-client-failed" else "9")
elif args == ["display-message", "-p", "#{pane_title}"]:
    title = (root / "title").read_text().strip()
    if mode == "fresh-suffix":
        title += " extra"
    if mode == "fresh-switched" and ["paste-buffer", "-p", "-d"] in calls:
        # A different full UUID with the same prefix appears just before Enter.
        title = title.replace(fresh_id, fresh_id[:-1] + "2")
    enter = ["send-keys", "Enter"]
    if enter in calls:
        if starts == 1 and (mode.startswith("reopen-") or mode in ("read-present", "read-ambiguous")):
            if mode == "reopen-stale":
                print("no server running on", socket_path, file=sys.stderr)
            else:
                print("private-terminal-canary", file=sys.stderr)
            sys.exit(1)
        if mode == "reopen-starting" and not (root / "warming").exists():
            (root / "warming").touch()
            title = "loading"
        if mode == "reopen-switched":
            title = title[:-1] + "2"
        if mode == "reopen-redraw" and (root / "checked").exists():
            title = title[:-1] + "2"
        if mode == "reopen-busy" and calls[calls.index(enter) + 1:].count(args) == 3:
            title = title.replace(" idle ", " busy ")
        if mode in ("precondition-wrong-id", "read-switched") or (
                mode == "read-redraw" and sum(c[0] == "capture-pane" for c in calls) > 4):
            title = title[:-1] + "2"
        if mode in ("precondition-busy", "scrollback", "read-busy") and args not in calls[calls.index(enter) + 1:]:
            title = title.replace(" idle ", " busy ")
        if mode.startswith("scrollback"):
            seen_history = any(c[0] == "capture-pane" and "-S" in c for c in calls)
            titles = calls[calls.index(enter) + 1:].count(args)
            if mode in ("scrollback-title", "scrollback-double") and titles == 0:
                sys.exit(1)
            if mode == "scrollback-final" and seen_history and titles == 1:
                sys.exit(1)
            if mode in ("scrollback-switched", "scrollback-changed") and seen_history:
                title = title[:-1] + "2"
    if mode == "reopen-redraw" and starts == 2:
        (root / "checked").touch()
    print("agy idle · remote" if mode == "local" else title)
elif args == ["load-buffer", "-"]:
    data = sys.stdin.buffer.read()
    assert data and all(32 <= b <= 126 for b in data)
    (root / "buffer").write_bytes(data)
elif args == ["send-keys", "Enter"]:
    import shlex, subprocess
    if mode == "disconnect" or mode.startswith("precondition"):
        sys.exit(1 if mode == "disconnect" else 0)
    command = (root / "buffer").read_text()
    argv = shlex.split(command)
    assert len(argv) == 4 and argv[:3] == ["python3", "-I", "-c"]
    (root / "receipt").write_bytes(subprocess.check_output(["/bin/sh", "-c", command], timeout=3))
'''

probe = r'''
import json, os, sys
from pathlib import Path

with (Path(os.environ["HOME"]) / "runs").open("ab") as f:
    f.write(b"ran\n" + sys.stdin.buffer.read())
if sys.argv[-1] == "large-output":
    import hashlib
    sys.stdout.buffer.write(hashlib.shake_256(b"scrollback").digest(256 * 1024))
elif sys.argv[-1] == "receipt-output":
    import hashlib
    # The offline fixture can see the synthetic job ID. Print a complete
    # conflicting packet as user data, followed by arbitrary binary bytes.
    [job] = (Path(os.environ["HOME"]) / "state" / "jobs").iterdir()
    empty = hashlib.sha256(b"").hexdigest()
    example = dict(job=job.name, exit=23, stdout="", stdout_dropped=0, stdout_sha256=empty,
                   stderr="", stderr_dropped=0, stderr_sha256=empty)
    sys.stdout.buffer.write(json.dumps(example, separators=(",", ":")).encode() +
                            b"\n\x00\xffctrl+o to expand" + b"x" * 3500)
else:
    print(json.dumps(sys.argv[1:]))
sys.stderr.buffer.write(b"diagnostic\n\x00\xff\x1b[2m\r")
sys.exit(int(sys.argv[1]))
'''

conversation = "f6d3a138-7805-430a-8702-d2c2369e6521"
remote = "● Ready\nremote workspace"
bash = "activated bash mode · esc to cancel"
collapsed = "! [Pasted text #1 $N chars]\n" + bash
toggle = ["send-keys", "-l", "!"]
paste = [toggle, ["load-buffer", "-"], ["paste-buffer", "-p", "-d"]]
retain = ["set-hook", "-g", "pane-died", "run-shell -b -d 30 -C kill-server", ";",
          "set-option", "-p", "remain-on-exit", "on", ";", "set-option", "-pq", "remain-on-exit-format", ""]
submit = [*paste, retain, ["send-keys", "Enter"]]


def check(mode, screens, actions, code=None, workspace=conversation, *, redraw=False):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for name, source in [("agy", fake), ("tmux", fake), ("argv probe", probe)]:
            path = root / name
            path.write_text(f"#!{sys.executable} -S\n" + source)
            path.chmod(0o700)
        (root / "python3").symlink_to(sys.executable)
        (root / "mode").write_text(mode)
        (root / "screens").write_text(json.dumps(screens))
        if redraw:
            (root / "redraw").touch()
        (root / "trace").touch()
        state = root / "state"
        env = dict(HOME=tmp, STRATO_STATE=str(state), PATH=tmp, TMUX="parent", GEMINI_API_KEY="dummy")
        args = [str(code or 0), "", "two words", "$HOME", "$(echo hi)", "*", "'quoted'", "a\nb", "--"]
        payload = b""
        script_input = None
        command = ["--", "argv probe", *args]
        scrollback = mode.startswith("scrollback")
        reopened = mode.startswith("reopen-")
        if scrollback:
            command = ["--tail", str(256 * 1024), *command, "large-output"]
        elif mode == "small-script":
            script_input = b"exec 'argv probe' \"$@\"\n"
            command = ["--script", "-", "--tail", "7", "--", *args]
        elif mode in ("python-stdin", "receipt-output"):
            command = ["--python", "-", "--", *args]
            if mode == "receipt-output":
                command.append(mode)
            script_input = probe.encode()
        elif mode == "binary-stdin":
            payload = b"private-gemini-input\r\n\0\x1a" + bytes(range(256))
            payload += shake_256(b"long terminal paste").digest(48 * 1024)
            command = ["--python", "argv probe", "--stdin", "-", "--", *args]
            script_input = payload
        elif mode == "empty-stdin":
            empty = root / "private-gemini-empty"
            empty.touch()
            command = ["--python", "-", "--stdin", empty.name, "--", *args]
            script_input = b"# private-gemini-source\n" + probe.encode()
        elif mode == "compressed-script":
            # The script alone exceeds the Gemini paste limit. Check every byte after decoding.
            payload = b"$HOME * $(echo hi) %s\n" * 8192
            script = root / "large script.sh"
            script.write_bytes(b"printf '%s' '" + payload + b"' | 'argv probe' \"$@\"\n")
            command = ["--script", script, "--", *args]
        executable = cli
        if mode == "upgrade":
            executable = root / "running"
            shutil.copy2(cli, executable)
        if mode == "trust":
            executable = root / "a user's $HOME \\ (test)" / "stratopass"
            executable.parent.mkdir()
            shutil.copy2(cli, executable)
        run = [executable, "run", "--provider", "gemini", "-w", workspace]
        explicit_stdin = mode in ("binary-stdin", "empty-stdin")
        if explicit_stdin:
            command = ["--tail", "7", *command]
            plan = subprocess.run([*run, "--dry-run", "--json", *command], cwd=root, env=env,
                                  input=script_input, capture_output=True, check=True, timeout=5)
            assert json.loads(plan.stdout)["state"] == "planned" and not plan.stderr
            assert not (root / "version-checked").exists() and not (root / "trace").read_bytes()
            assert not any(state.rglob("meta.json"))
        result = subprocess.run(
            [*run, *command],
            # A single simulated handshake starts many short-lived Python
            # processes. Intel macOS runners can exceed 8s during startup.
            cwd=root, env=env, input=script_input, capture_output=True,
            stdin=subprocess.DEVNULL if script_input is None else None,
            timeout=25 if sys.platform == "darwin" else 8,
        )
        listing = subprocess.run([cli, "list", "--json"], cwd=root, env=env,
                                 capture_output=True, check=True, timeout=5)
        [job] = json.loads(listing.stdout)
        calls = [json.loads(line) for line in (root / "trace").read_text().splitlines()]
        assert (root / "version-checked").exists() == (mode != "invalid"), (mode, result)
        assert job.get("exit") == code, (mode, job)
        assert job.get("terminal_frame_recovered") is (True if mode == "retained" else None), mode
        if mode in ("old", "invalid"):
            assert not calls, calls
        else:
            assert calls and calls[0][0] == "new-session", calls
            columns = int(calls[0][calls[0].index("-x") + 1])
            if mode == "binary-stdin":
                # This paste is just over 1,024 columns. It fits well short of 2,048.
                assert (columns - 16) * 60 >= (root / "buffer").stat().st_size
                assert columns <= 1536, columns
            if scrollback:
                assert columns == 4096
            launch = calls[0][calls[0].index("agy"):]
            assert launch[:2] == ["agy", "--settings"], launch
            if workspace == "new":
                assert launch[3:] == ["--remote-agent"] and "--resume" not in calls[0], launch
                assert job.get("remote_id") == (fresh_id if submit[-1] in actions else None), job
            else:
                assert launch[3:] == ["--remote-agent", "--resume", conversation], launch
            writes = [c for c in calls[1:] if c[0] not in ("capture-pane", "display-message")]
            started = reopened and mode != "reopen-client-failed"
            assert job.get("terminal_reopened") is (True if started else None), job
            if reopened:
                # The recovery client is read-only. Even a second disconnect
                # cannot submit the job again or start a third client.
                assert (root / "reopened").exists()
                expected_loss = "client_exit" if mode.startswith("reopen-client") else "server_missing"
                assert job["terminal_loss"] == expected_loss, job
                signalled = expected_loss == "client_exit" and mode != "reopen-client-invalid"
                assert job.get("terminal_signal") == (9 if signalled else None), job
                assert writes == [*actions, calls[0], ["kill-server"], ["kill-server"]], (mode, calls)
                assert (root / "runs").read_bytes() == b"ran\n"
                assert b"private-terminal-canary" not in result.stderr + listing.stdout
            else:
                assert writes == [*actions, ["kill-server"]], (mode, calls)
            if scrollback:
                assert job["remote_id"] == conversation, job
                histories = [i for i, c in enumerate(calls) if c[0] == "capture-pane" and "-S" in c]
                attempts = 2 if redraw or mode in ("scrollback-missed", "scrollback-lost") else 1
                assert len(histories) == attempts, (mode, calls)
                title = ["display-message", "-p", "#{pane_title}"]
                before = calls[calls.index(submit[-1]) + 1:histories[0]]
                assert before.count(title) >= (2 if mode == "scrollback" else 1), calls
                for history in histories:
                    assert calls[history - 1] == title, calls
                    if mode in ("scrollback-partial", "scrollback-double") or (
                            mode == "scrollback-lost" and history == histories[-1]):
                        assert calls[history + 1] == ["kill-server"], calls
                    else:
                        assert calls[history + 1] == title, calls
                if mode in ("scrollback-title", "scrollback-final"):
                    assert calls[calls.index(submit[-1]) + 1:].count(title) == 3, calls
            captures = calls.count(["capture-pane", "-p", "-J"])
            if redraw:
                # The busy title on success costs one extra visible read.
                assert captures == len(screens) + (3 if mode == "scrollback" else 2), calls
            if mode == "read-recovered":
                title = ["display-message", "-p", "#{pane_title}"]
                read = ["capture-pane", "-p", "-J"]
                assert calls[calls.index(submit[-1]) + 1:-1] == [read, title, read, title], calls
            if mode in ("fresh-uninitialized", "fresh-null", "fresh-absent"):
                assert 1 < captures <= len(screens), (mode, calls)
                assert (root / "title").read_text().strip() == "stratopass idle"
                assert ["display-message", "-p", "#{pane_title}"] in calls, calls
                assert "UUID" in job.get("message", ""), job
            else:
                assert captures >= len(screens), (mode, calls)
            if mode in ("fresh-trust", "fresh-approval", "fresh-switched"):
                # Refuse the unsafe frame itself, before the scripted terminal disappears.
                assert captures == len(screens), (mode, calls)
            if mode in ("fresh-ready", "fresh-switched"):
                title = ["display-message", "-p", "#{pane_title}"]
                assert title in calls[:calls.index(toggle)], calls
                end = calls.index(submit[-1]) if mode == "fresh-ready" else len(calls)
                assert title in calls[calls.index(paste[-1]) + 1:end], calls
        if code is None:
            expected = "unknown" if submit[-1] in actions else "blocked"
            assert result.returncode != 0 and job["state"] == expected, (mode, job, result)
            if reopened or scrollback or mode.startswith("read-") or mode in ("damaged", "tampered", "visible-conflict"):
                assert captures > len(screens) and (root / "runs").read_bytes() == b"ran\n", calls
                assert not result.stdout
                assert not list(state.rglob("stderr")) and not list(state.rglob("receipt.json"))
            else:
                assert not (root / "runs").exists()
            assert not list(state.rglob("stdout"))
            if reopened or mode.startswith("read-") or mode in (
                    "visible-conflict", "scrollback-switched", "scrollback-changed",
                    "scrollback-lost", "scrollback-partial", "scrollback-double"):
                cause = "terminal_capture_failed"
                if mode in ("read-switched", "read-busy", "read-redraw", "scrollback-switched", "scrollback-changed",
                            "reopen-switched", "reopen-redraw", "reopen-busy"):
                    cause = "session_unverified"
                elif mode in ("visible-conflict", "reopen-conflict"):
                    cause = "receipt_conflict"
                elif mode in ("reopen-missing", "reopen-client-missing", "reopen-client-failed",
                              "reopen-trust", "reopen-partial"):
                    cause = "receipt_unconfirmed"
                if mode.startswith("read-"):
                    assert captures == len(screens) + (2 if mode in ("read-lost", "read-redraw") else 1), calls
                report = subprocess.check_output([cli, "health", "--json"], cwd=root, env=env, timeout=5)
                assert json.loads(report)["reason_counts"].get(cause) == 1, (mode, job, report)
                if mode in ("reopen-client-missing", "reopen-client-failed"):
                    assert job["exit"] is None and result.returncode == 125
                    assert json.loads(report)["recent_failures"][0]["terminal_signal"] == 9
                    notice = b"Local Gemini client stopped on signal 9."
                    assert notice in result.stderr
                    for action in ("status", "wait", "result"):
                        saved = subprocess.run([cli, action, job["id"]], cwd=root, env=env,
                                               capture_output=True, timeout=5)
                        assert saved.returncode == (0 if action == "status" else 125)
                        output = saved.stdout if action == "status" else saved.stderr
                        assert output.count(notice) == 1 and b"before retrying" in output
                        assert b"canary" not in output
                    assert (root / "runs").read_bytes() == b"ran\n"
                assert b"canary" not in report + result.stderr + listing.stdout
                assert b"argv probe" not in report
            if mode == "disconnect":
                report = subprocess.check_output([cli, "health", "--json"], cwd=root, env=env, timeout=5)
                assert json.loads(report)["reason_counts"]["terminal_input_unconfirmed"] == 1
                assert b"canary" not in report and b"argv probe" not in report
            if mode.startswith("precondition"):
                after_enter = calls[calls.index(submit[-1]) + 1:]
                assert ["display-message", "-p", "#{pane_title}"] in after_enter, calls
                if mode == "precondition-wrong-id":
                    # The unrelated error is ignored until the next capture disconnects.
                    assert "failed a precondition" not in job["message"] and captures == len(screens) + 1, job
                else:
                    assert "failed a precondition" in job["message"] and captures == len(screens), job
                assert "canary" not in job["message"] and not result.stdout, result
        else:
            assert result.returncode == code, result
            assert job["state"] == ("failed" if code else "done"), job
            assert (root / "runs").read_bytes() == b"ran\n" + payload
            if mode == "python-stdin" or explicit_stdin:
                assert job["python_script"] is True, job
            elif mode == "compressed-script":
                assert (root / "buffer").stat().st_size < 128 * 1024 < len(payload)
            if explicit_stdin:
                assert job["mode"] == "direct" and "usage" not in job
                for marker in (b"private-gemini-", base64.b64encode(script_input)):
                    assert marker not in plan.stdout + listing.stdout + listing.stderr
                    assert all(marker not in p.read_bytes() for p in state.rglob("*") if p.is_file())
            [out] = state.rglob("stdout")
            diagnostic = b"diagnostic\n\x00\xff\x1b[2m\r"
            if mode == "small-script":
                wire = (root / "buffer").read_bytes()
                assert wire.count(base64.b64encode(script_input)) == 1
            if mode == "small-script" or explicit_stdin:
                expected = (json.dumps(args) + "\n").encode()
                assert out.read_bytes() == result.stdout == expected[-7:]
                assert job["stdout_dropped"] == len(expected) - 7
                assert job["stderr_dropped"] == len(diagnostic) - 7
                diagnostic = diagnostic[-7:]
                assert result.stderr == diagnostic
            elif mode == "receipt-output":
                assert out.read_bytes() == result.stdout
                line, tail = result.stdout.split(b"\n", 1)
                example = json.loads(line)
                assert example["job"] == job["id"] and example["exit"] == 23
                assert tail == b"\x00\xffctrl+o to expand" + b"x" * 3500
            elif scrollback:
                assert out.read_bytes() == result.stdout == shake_256(b"scrollback").digest(256 * 1024)
                assert job["stdout_dropped"] == job["stderr_dropped"] == 0, job
            else:
                assert json.loads(out.read_bytes()) == args
            assert out.with_name("stderr").read_bytes() == diagnostic


def check_title(data, expected="busy"):
    payload = data if isinstance(data, bytes) else json.dumps(data).encode()
    result = subprocess.run([cli, "--gemini-title"], env={"PATH": "/nonexistent"},
                            input=payload, capture_output=True, check=True, timeout=3)
    assert result.stdout == f"stratopass {expected}\n".encode() and not result.stderr, result


idle = dict(agent_state="idle", conversation_id=conversation.upper(), pending_input_count=0,
            email="private", workspace={"agent_state": "working"})
for bad in (b"", b"[]", b"null", b'{"agent_state":"idle"', b'{"agent_state":"busy","agent_state":"idle"}',
            json.dumps(idle).encode() + b"\0suffix", b"[" * 2000 + b"]" * 2000,
            json.dumps(idle).encode() + b" " * (1024 * 1024)):
    check_title(bad)
for key, values in (("pending_input_count", (1, -1, True, "0", [])),
                    ("agent_state", ("working", "idle " + conversation, None, ["idle"])),
                    ("conversation_id", (conversation[:8], conversation + "\n", False, {}))):
    for value in values:
        check_title({**idle, key: value})
check_title(idle, "idle " + conversation)
check_title({"agent_state": "idle"}, "idle")
check("invalid", [], [], workspace="my-project")
check("invalid", [], [], workspace=conversation[:8])
check("invalid", [], [], workspace=conversation[:-1] + ";")
check("old", [], [])
check("trust", [remote + "\nDo you trust this folder?"], [])
check("no-remote", ["workspace"], [])
check("draft", ["● Ready\n" + conversation], [])
check("mismatch", [remote], [])
check("same-prefix", [remote], [])
check("busy", [remote], [])
check("queued", [remote], [])
check("old-footer", [remote, bash + "\nreply" * 7 + "\nremote workspace"], [toggle])
check("loading", [remote + "\nLoading conversation"], [])
check("rejected", [remote + "\nConversation Not Opened"], [])
check("local-id", [remote + "\nis a local conversation"], [])
check("uninitialized", [remote + "\nsend a message first to run bash commands"], [])
check("no-sandbox", [remote, bash + "\nsend a message first to run bash commands"], [toggle])
check("local", [remote], [])
check("no-bash", [remote, remote], [toggle])
check("lost-bash", [remote, bash, remote], paste)
check("approval", [remote, bash, bash + "\nAllow once"], paste)
check("lost-paste", [remote, bash, bash], paste)
check("wrong-length", [remote, bash, "! [Pasted text #1 42 chars]\n" + bash], paste)
check("not-bash", [remote, bash, "❯ [Pasted text #1 $N chars]"], paste)
check("disconnect", [remote, bash, collapsed], submit)
# Only an empty read may be retried, once, while the original session is still idle.
check("read-recovered", [remote, bash, collapsed], submit, 0)
check("retained", [remote, bash, collapsed], submit, 23)
for lost in ("read-present", "read-ambiguous", "read-lost", "read-partial",
             "read-error", "read-switched", "read-busy", "read-redraw"):
    check(lost, [remote, bash, collapsed], submit)
check("reopen-loading", [remote, bash, collapsed], submit, 0)
check("reopen-client", [remote, bash, collapsed], submit, 0)
check("reopen-client-invalid", [remote, bash, collapsed], submit, 0)
check("reopen-client-missing", [remote, bash, collapsed], submit)
check("reopen-client-failed", [remote, bash, collapsed], submit)
check("reopen-late", [remote, bash, collapsed], submit, 0)
check("reopen-starting", [remote, bash, collapsed], submit, 0)
check("reopen-stale", [remote, bash, collapsed], submit, 0)
check("reopen-exit", [remote, bash, collapsed], submit, 17)
for lost in ("reopen-missing", "reopen-partial", "reopen-busy", "reopen-switched", "reopen-redraw", "reopen-trust",
             "reopen-twice", "reopen-conflict"):
    check(lost, [remote, bash, collapsed], submit)
check("damaged", [remote, bash, collapsed], submit)
check("tampered", [remote, bash, collapsed], submit)
check("scrollback", [remote, bash, collapsed], submit, 17)
# The visible pane, history and title checks share one retry. A partial
# capture or a changed conversation must never authorize another read.
for phase in ("title", "missed", "final"):
    check("scrollback-" + phase, [remote, bash, collapsed], submit, 17)
for failure in ("lost", "partial", "changed", "double"):
    check("scrollback-" + failure, [remote, bash, collapsed], submit)
check("scrollback-switched", [remote, bash, collapsed], submit)
check("scrollback-conflict", [remote, bash, collapsed], submit)
error = "\n  ⎿  sending command to remote terminal: failed_precondition: canary"
rejected = "● ! $COMMAND" + error
check("precondition", [remote, bash, collapsed, "● ! older command" + error, rejected], submit)
check("precondition-wrapped", [remote, bash, collapsed,
                               "● ! $WRAPPED\n  ⎿  sending command to\n     remote terminal:\n     failed_precondition: canary"], submit)
check("precondition-wrong-id", [remote, bash, collapsed, rejected], submit)
# The pane stays unchanged while the conversation title goes from busy to idle.
check("precondition-busy", [remote, bash, collapsed, rejected, rejected], submit)
check("stale-before-receipt", [remote, bash, collapsed, "● ! $COMMAND old" + error + "\n● ! $COMMAND"], submit, 0)
check("success", ["Loading conversation", remote, bash, bash, collapsed], submit, 0)
check("title-wake", ["Loading conversation", remote, bash, collapsed, "running", "running"], submit, 23)
if sys.platform.startswith("linux"):
    check("upgrade", [remote, bash, collapsed], submit, 23)
check("small-script", [remote, bash, "! $COMMAND\n" + bash], submit, 23)
check("python-stdin", [remote, bash, "! $COMMAND\n" + bash], submit, 23, workspace=conversation.upper())
check("binary-stdin", [remote, bash, collapsed], submit, 23)
check("empty-stdin", [remote, bash, collapsed], submit, 0)
check("compressed-script", [remote, bash, collapsed], submit, 37)
check("expand", [remote, bash, collapsed], [*submit, ["send-keys", "C-o"]], 0)
check("scrollback", [remote, bash, collapsed, collapsed], submit, 17, redraw=True)
check("scrollback-conflict", [remote, bash, collapsed, collapsed], submit, redraw=True)
check("receipt-output", [remote, bash, collapsed], submit, 17)
check("scrollback-history-only", [remote, bash, collapsed, collapsed], submit)
check("scrollback-nested", [remote, bash, collapsed, collapsed], submit, 17)
check("clipped-echo", [remote, bash, collapsed], submit, 23)
check("visible-conflict", [remote, bash, collapsed], submit)

# Keep the idle pane available past the UUID grace period, before fake tmux disconnects.
for missing in ("fresh-uninitialized", "fresh-null", "fresh-absent"):
    check(missing, [remote] * 8, [], workspace="new")
check("fresh-short", [remote], [], workspace="new")
check("fresh-malformed", [remote], [], workspace="new")
check("fresh-suffix", [remote], [], workspace="new")
check("queued", [remote], [], workspace="new")
check("fresh-trust", [remote + "\nDo you trust this folder?"], [], workspace="new")
check("fresh-approval", [remote, bash, collapsed + "\nAllow once"], paste, workspace="new")
check("fresh-switched", [remote, bash, collapsed], paste, workspace="new")
check("disconnect", [remote, bash, collapsed], submit, workspace="new")
check("fresh-ready", [remote, bash, collapsed], submit, 0, workspace="new")

def compact(prompt):
    return remote + "\n──────\n" + prompt + "\n──────\nremote"

check("success", [compact(">"), compact("!"), compact("!"), compact("! [Pasted text #1 $N chars]")], submit, 0)
check("no-bash", [compact(">"), compact("> !")], [toggle])

check("extra-prefix", [compact(">"), compact("!"), compact("! stale ! [Pasted text #1 $N chars]")], paste)
check("changed-mode", [compact(">"), compact("!"), collapsed], paste)
stale = compact("! [Pasted text #1 $N chars]").rsplit("\n", 1)[0]
check("back-to-chat", [compact(">"), compact("!"), stale + "\n  > [Pasted text #1 $N chars]"], paste)

check("success", [compact(">"), compact("!"), compact("! $COMMAND")], submit, 0)
check("stale-suffix", [remote, bash, "! $COMMAND stale\n" + bash], paste)
check("stale-label", [remote, bash, "! [Pasted text #1 $N chars] extra\n" + bash], paste)
check("second-input", [remote, bash, "! $COMMAND\n! stale\n" + bash], paste)
check("new-empty-input", [compact(">"), compact("!"), stale + "\n  !  "], paste)
