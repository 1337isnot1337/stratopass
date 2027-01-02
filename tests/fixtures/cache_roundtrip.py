"""Opt-in live smoke test. Upload synthetic bytes under a random, disposable key."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cli", type=Path)
    parser.add_argument("remote", help="configured rclone remote name, without colon")
    parser.add_argument("--mib", type=int, default=1)
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", args.remote) or not 1 <= args.mib <= 64:
        parser.error("expected a named remote and 1 to 64 MiB")
    cli = args.cli.resolve(strict=True)
    key = "test-" + secrets.token_hex(16)
    item = f"{args.remote}:StratoPass/cache-v1/{key}.tar.gz"
    print("Disposable object:", item, flush=True)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        env = dict(os.environ, STRATO_STATE=str(root / "state"))
        payload = os.urandom(args.mib * 1024**2)
        digest = hashlib.sha256(payload).hexdigest().encode()
        (root / "input").write_bytes(payload)

        def run(name, program, status, events):
            work = root / name
            work.mkdir()
            result = subprocess.run(
                [cli, "run", "--provider", "local", "--cwd", work,
                 "--cache", f"{args.remote}:{key}:target", "--", sys.executable, "-I", "-c",
                 "from pathlib import Path; import hashlib, shutil; " + program],
                env=env, capture_output=True, timeout=300)
            print(name, result.stderr.decode(errors="replace").strip(), flush=True)
            assert result.returncode == status and result.stderr.splitlines() == [
                b"stratopass cache: " + event for event in events], result
            return result.stdout.strip()

        run("cold", "Path('target').mkdir(); shutil.copy('../input', 'target/blob')",
            0, [b"miss", b"saved"])
        try:
            run("failed", "Path('target/blob').write_bytes(b'broken'); raise SystemExit(23)",
                23, [b"restored"])
            restored = run("fresh", "print(hashlib.sha256(Path('target/blob').read_bytes()).hexdigest())",
                           0, [b"restored", b"saved"])
            assert restored == digest, "restored data differs"
            print(f"Verified {args.mib} MiB in a fresh checkout after a failed build")
        finally:
            subprocess.run(["rclone", "deletefile", "--ask-password=false", "--", item],
                           check=True, timeout=90)
            print("Removed disposable object")


if __name__ == "__main__":
    main()
