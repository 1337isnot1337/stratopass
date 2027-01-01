"""Check explicit file snapshots, privacy, isolation and batch preflight on all three platforms."""

from base64 import b64encode
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

cli = Path(sys.argv[1]).resolve(strict=True)
local = ["--provider", "local", "--timeout", "10"]
python = ["--", sys.executable, "-I", "-c"]
limit = 1024 * 1024

with tempfile.TemporaryDirectory(prefix="stratopass files ") as tmp:
    root = Path(tmp).resolve()
    state = root / "jobs state"
    runtime = ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH")
    env = {k: os.environ[k] for k in runtime if k in os.environ}
    env.update(HOME=tmp, USERPROFILE=tmp, APPDATA=tmp, LOCALAPPDATA=tmp, TEMP=tmp, TMP=tmp, TMPDIR=tmp,
               PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"],
               STRATO_STATE=str(state), STRATO_CONFIG=str(root / "config.json"))

    def run(*args, code=0, err=b"", payload=b"unused"):
        p = subprocess.run([cli, *args], input=payload, cwd=root, env=env,
                           capture_output=True, timeout=20)
        assert (p.returncode, p.stderr) == (code, err), (p.returncode, p.stderr[:512], p.stdout[:256])
        return p.stdout

    def reject(*args, payload=b""):
        p = subprocess.run([cli, *args], input=payload, cwd=root, env=env, capture_output=True, timeout=15)
        assert p.returncode == 125 and p.stderr and not p.stdout, (p.returncode, p.stderr[:256])
        assert b"private" not in p.stderr and not marker.exists() and not any(state.rglob("meta.json"))
        return p.stderr

    source = root / "private"
    parent = root / "remote working directory"
    parent.mkdir()
    source.mkdir()
    data = b"private-data\0\xff\r\n\x1a" + bytes(range(256))
    name = "private/sub 雪 & '$HOME' %PATH%.bin"
    (root / name).write_bytes(data)
    (source / "other").write_bytes(b"never sent")
    (root / "-").touch()
    marker = root / "ran"
    manifest = root / "rows.json"
    touch = [*local, *python, "from pathlib import Path; Path('ran').touch()"]
    pair = ["--file", name, "--file", "./-"]
    noop = [*python, "pass"]

    def rows(*entries):
        manifest.write_text(json.dumps(entries), encoding="utf-8")
        return manifest

    # Bad inputs must fail before dispatch. Never echo the pathname in the error.
    for path in ("-", "--file", "private", "private/missing", "../private", "private/../-",
                 str(root / name), "private//other", "private/./other", "C:/private"):
        reject("submit", *local, "--file", path, *noop)
    reject("run", *local, *pair)
    for conflict in ("--stdin", "--python", "--script"):
        reject("run", *local, *pair, conflict, "private/other", *noop)
    reject("run", *local, *pair, "--file", "./" + name, *noop)
    reject("batch", rows(touch, [*local, "--file", "private/missing", *noop]))
    if os.name != "nt":
        (root / "linked").symlink_to(source, target_is_directory=True)
        (root / "leaf").symlink_to(source / "other")
        os.mkfifo(root / "pipe")
        for path in ("linked/other", "leaf", "pipe"):
            reject("run", *local, "--file", path, *noop)
        reject("batch", rows(touch, [*local, "--stdin", "linked/other", *noop],
                             [*local, "--file", "linked/other", *noop]))

    # A missing final NUL or an empty entry must never send a partial selection.
    listed = source / "names"
    selection = name.encode("utf-8") + b"\0./-\0"
    opts = ["--files0-from", listed]
    for bad in (b"", b"\0", b"private/other", selection[:-1], selection + b"\0",
                b"../private\0", b"private//other\0", b"\xff\0", selection + b"./-\0",
                b"x" * limit + b"\0"):
        listed.write_bytes(bad)
        reject("run", *local, *opts, *noop)
        reject("submit", *local, "--files0-from", "-", *noop, payload=bad)
    listed.write_bytes(selection)
    # Reuse only a complete match. Changing the selection or an explicit path
    # must still validate the new inputs before the first row can run.
    valid = [*local, "--files0-from", str(listed), *noop]
    missing = source / "new-list"
    missing.write_bytes(b"private/missing\0")
    for other in ([*local, "--files0-from", str(missing), *noop],
                  [*local, "--file", "private/missing", "--files0-from", str(listed), *noop]):
        assert b"batch entry 4" in reject("batch", rows(touch, valid, valid, other))
    # The first local row needs only headers. A terminal preview also needs
    # the actual bytes. Repeated terminal rows must have the same wire size.
    terminal = ["--provider", "gemini", "-w", "new", "--files0-from", str(listed), *noop]
    previews = json.loads(run("batch", rows(valid, terminal, terminal, valid), "--dry-run", "--json"))
    assert previews[0] == previews[3] and previews[1] == previews[2]
    assert previews[1]["command_bytes"] > 0 and all(row["files"] == 2 for row in previews)
    reject("run", *local, *opts, *opts, *noop)
    reject("run", *local, *opts, "--file", name, *noop)
    reject("run", *local, "--files0-from", "private/nonexistent", *noop)
    reject("batch", rows(touch, [*local, "--files0-from", "-", *noop]))
    for conflict in ("--stdin", "--python", "--script"):
        reject("run", *local, *opts, conflict, "private/other", *noop)
    if os.name != "nt":
        for bad in (b"linked/other\0", b"leaf\0", b"pipe\0"):
            reject("run", *local, "--files0-from", "-", *noop, payload=bad)
        odd = "private/line\nbreak"
        (root / odd).write_bytes(data)
        run("run", "--dry-run", *local, "--files0-from", "-", *noop, payload=odd.encode() + b"\0")

    # A full frame fits exactly. One byte of excess and a fifth distinct MiB fail.
    bulk = root / "private-bulk"
    head = len(b'["private-bulk",1048576]\n')
    bulk.write_bytes(b"x" * (limit - head))
    large = [*local, "--file", bulk.name, *noop]
    run("run", "--dry-run", *large)
    assert run("batch", rows(large, large), "--check") == b"planned\t2\n"
    # The first file fits exactly. Even an empty second file needs a frame.
    extra = [*local, "--file", bulk.name, "--file", "./-", *noop]
    for flags in (("--check",), ("--dry-run", "--json"), ()):
        assert b"1 MiB" in reject("batch", rows(touch, extra), *flags)
    with bulk.open("ab") as stream:
        stream.write(b"x")
    assert b"1 MiB" in reject("run", "--dry-run", *large)
    listed.write_bytes(bulk.name.encode() + b"\0")
    assert b"1 MiB" in reject("run", "--dry-run", *local, *opts, *noop)
    listed.write_bytes(selection)
    bulk.write_bytes(b"x" * (limit - head))
    group = []
    for i in range(5):
        file = root / ("bulk-" + str(i))
        file.write_bytes(b"x" * (limit - 64))
        group.append([*local, "--file", file.name, *noop])
    assert run("batch", rows(*group[:4], group[0]), "--check") == b"planned\t5\n"
    assert b"4 MiB" in reject("batch", rows(touch, *group), "--check")
    assert b"4 MiB" in reject("batch", rows(touch, *group[:4], [*local, "--stdin", name, *noop]))
    listed.write_bytes(b"./-\0" * 100)
    assert b"4 MiB" in reject("batch", rows(touch, *group[:4], [*local, "--files0-from", str(listed), *noop]))
    listed.write_bytes(selection)

    literal = ["two words", "", "$(touch injected)", "--file"]
    body = """import sys
from pathlib import Path
p=Path(sys.argv[1])
assert Path.cwd().parent == Path(sys.argv[2]).resolve()
assert sys.argv[3:] == ['two words', '', '$(touch injected)', '--file']
assert set(Path('.').iterdir()) == {Path('-'), Path('private')}
assert list(p.parent.iterdir()) == [p] and Path('-').read_bytes() == b''
assert sys.stdin.buffer.read() == b''
sys.stdout.buffer.write(p.read_bytes())
p.write_bytes(b'changed')
sys.stderr.buffer.write(b'diagnostic')
sys.exit(23)"""
    command = [*python, body, name, str(parent), *literal]
    row = [*local, *pair, "--cwd", str(parent), *command]
    plan = run("run", "--dry-run", "--json", *row)
    assert b"private" not in plan and not any(state.rglob("meta.json"))
    preview = json.loads(plan)
    assert preview["files"] == 2 and preview["argc"] == len(command) - 1
    assert run("run", *row, code=23, err=b"diagnostic") == data
    for selected, payload in ((opts, b""), (["--files0-from", "-"], selection),
                              (["--file", name, "--files0-from", "-"], b"./-\0")):
        staged = [*local, *selected, "--cwd", str(parent), *command]
        assert json.loads(run("run", "--dry-run", "--json", *staged, payload=payload)) == preview
        assert run("run", *staged, payload=payload, code=23, err=b"diagnostic") == data
    assert (root / name).read_bytes() == data and not list(parent.iterdir())
    assert not list(root.rglob("injected"))
    script = root / "private-run.py"
    script.write_text("import sys\nfrom pathlib import Path\n"
                      "sys.stdout.buffer.write(Path(sys.argv[1]).read_bytes())\n", encoding="utf-8")
    read = [*local, "--file", name, "--file", script.name, "--", sys.executable, "-I", script.name, name]
    names = (name + "\0" + script.name + "\0").encode("utf-8")
    from_list = [*local, "--files0-from", "-", "--", sys.executable, "-I", script.name, name]
    submitted = json.loads(run("submit", "--json", *from_list, payload=names))
    assert run("wait", submitted["id"]) == data
    job = json.loads(run("submit", "--json", *read))
    assert run("wait", job["id"]) == data
    assert not list(root.glob("stratopass-*"))

    # Workers share the preflight snapshot even if row one moves an entire source directory.
    move = [*local, *python, "from pathlib import Path; Path('private').rename('moved')"]
    listed.write_bytes(names)
    batch_read = [*local, "--files0-from", str(listed), "--", sys.executable, "-I", script.name, name]
    batch = rows(move, read, batch_read, [*local, "--stdin", name, *python,
                                   "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"])
    dry = run("batch", batch, "--dry-run", "--json")
    assert b"private" not in dry and json.loads(dry)[1]["files"] == 2
    _, *results = json.loads(run("batch", batch, "--json", "--jobs", "1"))
    assert not source.exists() and len(results) == 3
    assert all(run("result", r["id"]) == data for r in results)
    assert not list(root.glob("stratopass-*"))
    for meta in state.rglob("meta.json"):
        saved = meta.read_bytes()
        assert b"private" not in saved and b64encode(data) not in saved
        assert not (meta.parent / "request").exists() and not (meta.parent / "stdin").exists()
