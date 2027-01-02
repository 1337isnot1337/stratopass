"""Exercise shell completion offline without a CLI, accounts or providers."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


scripts = Path(__file__).resolve().parents[1] / "completions"
bash = """
source "$1" || exit 1
shift
COMP_WORDS=(stratopass "$@")
COMP_CWORD=$#
compopt() { :; }  # Outside interactive completion, compopt would report an error.
_stratopass
printf '%s\\n' "${COMPREPLY[@]}"
"""
fish = """
set fish_complete_path
source "$argv[1]"; or exit 1
complete -C "stratopass $argv[2]"
"""


def check(shell, command, expected=(), excluded=()):
    args = [str(scripts / ("stratopass." + shell))]
    if shell == "bash":
        args.extend(command.split(" "))  # Preserve the empty word after a space.
    else:
        args.append(command)
    result = subprocess.run([*shells[shell], *args], cwd=tmp, env={"HOME": tmp, "PATH": tmp + "/bin"},
                            capture_output=True, text=True, check=True, timeout=5)
    options = {line.split("\t")[0] for line in result.stdout.splitlines()}
    assert set(expected) <= options and not options.intersection(excluded), (shell, command, result)


shells = {}
bash_path = shutil.which("bash")
fish_path = shutil.which("fish")
if bash_path and subprocess.call([bash_path, "-c", "(( BASH_VERSINFO[0] >= 4 ))"], env={}) == 0:
    shells["bash"] = [bash_path, "--norc", "-c", bash, "bash"]
if fish_path:
    shells["fish"] = [fish_path, "--no-config", "-c", fish]
with tempfile.TemporaryDirectory() as tmp:
    if len(sys.argv) == 2:
        cli = Path(sys.argv[1]).resolve(strict=True)
        for name in ("bash", "fish"):
            output = subprocess.check_output([cli, "completion", name], cwd=tmp, timeout=5,
                                             env={"HOME": tmp, "PATH": tmp})
            assert output == (scripts / ("stratopass." + name)).read_bytes()
    (Path(tmp) / "sample.bin").touch()
    (Path(tmp) / "bin").mkdir()  # Outside the working directory, so only command completion finds it.
    (Path(tmp) / "bin/zzprog").write_text("#!/bin/sh\n")
    (Path(tmp) / "bin/zzprog").chmod(0o700)
    if "bash" in shells:
        # Interactive Bash splits words at : and =.
        check("bash", "run --provider grok --env https : //h/o/r --file f --", {"--file"}, {"--stdin"})
        check("bash", "run --pass-env A = b --file f --", {"--file"}, {"--stdin"})
        check("bash", "run --cache drive : --", (), {"--timeout"})
        check("bash", "run --cache drive : key --", {"--timeout"})
    jobs = Path(tmp) / ".local/state/stratopass/jobs"
    first, second, third = "0123456789abcdef", "0123456789abcdee", "fedcba9876543210"
    for job in (first, second, third, "not-a-job"):
        (jobs / job).mkdir(parents=True)
    (jobs / "aaaaaaaaaaaaaaaa").touch()
    for shell in shells:
        check(shell, "comp", {"completion"})
        check(shell, "completion ", {"bash", "fish"})
        check(shell, "completion fish ", (), {"bash", "fish"})
        check(shell, "accounts --", {"--ready", "--brief", "--json"})
        check(shell, "list --", {"--account", "--limit", "--state", "--brief", "--json", "--truncated"})
        check(shell, "list --truncated --", {"--limit", "--state", "--brief", "--json"}, {"--truncated"})
        check(shell, "list --state ", {"queued", "unknown", "awaiting_receipt", "failed"}, {"--json"})
        check(shell, "list --account lab --brief --", {"--state", "--limit"},
              {"--account", "--json", "--brief"})
        check(shell, "list --state unknown --json --", {"--limit", "--account"}, {"--state", "--brief"})
        check(shell, "health --", {"--account", "--provider", "--since", "--brief", "--json"})
        check(shell, "stats --", {"--account", "--provider", "--since", "--by-account", "--timings", "--json"}, {"--brief"})
        check(shell, "stats --timings --", {"--by-account", "--json", "--provider"}, {"--timings"})
        check(shell, "stats --by-account --timings --", {"--since", "--json"}, {"--timings", "--by-account"})
        check(shell, "stats --by-account --", {"--account", "--json", "--provider"}, {"--by-account"})
        check(shell, "health --", {"--since"}, {"--by-account", "--timings"})
        check(shell, "list --", {"--account"}, {"--by-account"})
        check(shell, "stats --since 3600 --account lab --", {"--provider", "--json"},
              {"--account", "--since", "--brief"})
        for command in ("list", "health", "stats"):
            check(shell, command + " --account lab --", {"--provider"})
            check(shell, command + " --provider codex-agent --", {"--account"}, {"--provider"})
            check(shell, command + " --account lab --provider ",
                  {"codex", "codex-agent", "claude", "grok", "gemini", "colab", "colab-ssh",
                   "local", "ssh", "raft", "dock"}, {"--account", "--json"})
        check(shell, "health --account lab --", {"--since", "--brief", "--json"}, {"--account"})
        check(shell, "run --", {"--brief", "--json", "--dry-run", "--require-complete"})
        check(shell, "submit --", {"--json", "--dry-run"}, {"--brief", "--require-complete"})
        check(shell, "run --require-complete --provider codex --", {"--capture", "--file"},
              {"--require-complete", "--brief", "--json", "--dry-run", "--provider"})
        check(shell, "run --brief --account edge --", {"--file", "--wait-slot"},
              {"--brief", "--json", "--dry-run", "--account", "--require-complete"})
        check(shell, "run --json --", {"--dry-run"}, {"--brief", "--require-complete"})
        check(shell, "run --dry-run --", {"--json"}, {"--brief", "--require-complete"})
        for action in ("run", "submit"):
            check(shell, action + " --account edge --", {"--file", "--files0-from", "--stdin", "--python", "--script", "--wait-slot"})
            check(shell, action + " --python - --wait-slot 1 --", {"--stdin", "--account"},
                  {"--python", "--script", "--wait-slot", "--provider", "--workspace"})
            check(shell, action + " --stdin sample.bin --script - --provider local --",
                  {"--timeout"}, {"--stdin", "--python", "--script", "--wait-slot"})
            check(shell, action + " --account edge --wait-slot ", (), {"--stdin", "--python", "--wait-slot"})
            check(shell, action + " --provider ssh --", {"--cache", "--pass-env", "--check-git"})
            check(shell, action + " --check-git --pass-env HOME --", {"--pass-env", "--stdin"},
                  {"--check-git", "--file", "--files0-from"})
            check(shell, action + " --file sample.bin --", {"--pass-env"}, {"--check-git"})
            check(shell, action + " --provider local --", {"--pass-env"}, {"--check-git"})
            check(shell, action + " --cache drive:key:target --", {"--stdin"},
                  {"--file", "--files0-from", "--script", "--python", "--cache"})
            check(shell, action + " --provider claude --", (), {"--cache"})
            check(shell, action + " --file ", {"sample.bin"}, {"-"})
            check(shell, action + " --files0-from ", {"sample.bin", "-"})
            check(shell, action + " --files0-from - --", {"--file", "--timeout"},
                  {"--script", "--python", "--stdin", "--files0-from"})
            check(shell, action + " --file sample.bin --", {"--file", "--files0-from", "--timeout"},
                  {"--script", "--python", "--stdin"})
            check(shell, action + " --stdin sample.bin --", {"--script", "--python"}, {"--file", "--files0-from"})
            check(shell, action + " --script sample.bin --", {"--stdin"}, {"--file", "--files0-from"})
            check(shell, action + " --stdin ", {"-", "sample.bin"})
            check(shell, action + " --stdin - --python ", {"sample.bin"}, {"-"})
        check(shell, "run --provider grok --", {"--env"}, {"--workspace", "--capture", "--cache"})
        check(shell, "accounts add g --provider grok --", {"--env", "--bin"}, {"--launcher-dir"})
        check(shell, "accounts add g --provider grok --env x --", {"--bin"}, {"--env"})
        check(shell, "accounts add g --provider gemini --", {"--launcher-dir"}, {"--env"})
        check(shell, "accounts add g --provider gemini --launcher-dir /x --", {"--bin"}, {"--launcher-dir"})
        for option in ("--cache r:k:t", "--file sample.bin", "--files0-from sample.bin"):
            check(shell, f"run {option} -- zzpr", {"zzprog"})
        check(shell, "run --script sample.bin -- zzpr", (), {"zzprog"})
        check(shell, "batch sample.bin --", {"--check", "--json", "--dry-run", "--brief", "--jobs", "--one-per-account"})
        check(shell, "batch sample.bin --brief --", {"--jobs", "--one-per-account"},
              {"--brief", "--check", "--json", "--dry-run"})
        check(shell, "batch sample.bin --check --", {"--jobs", "--one-per-account"},
              {"--check", "--json", "--dry-run", "--brief"})
        check(shell, "batch sample.bin --jobs 2 --one-per-account --", {"--check", "--json", "--dry-run"},
              {"--jobs", "--one-per-account"})
        check(shell, "batch sample.bin --one-per-account --check --", {"--jobs"},
              {"--one-per-account", "--json", "--dry-run", "--check"})
        check(shell, "batch sample.bin --json --", {"--dry-run"}, {"--check", "--brief"})
        check(shell, "batch sample.bin --dry-run --", {"--json"}, {"--check", "--brief"})
        check(shell, "batch sample.bin --jobs 1 --", {"--check"}, {"--jobs"})
        for action in ("status", "wait", "result"):
            check(shell, action + " 0123456789abcdef --", {"--brief", "--json"})
            check(shell, action + " 0123456789abcdef --brief --", (), {"--json", "--tail", "--require-complete"})
        check(shell, "logs 0123456789abcdef --", {"--tail"}, {"--brief"})
        check(shell, f"result {first} --", {"--tail", "--require-complete", "--save-stdout"})
        check(shell, f"result {first} --save-stdout ", (), {"--brief", "--tail", "--json", "--require-complete"})
        check(shell, f"result {first} --save-stdout out --", (), {"--save-stdout", "--tail", "--json"})
        check(shell, f"wait {first} --", {"--tail", "--require-complete"}, {"--save-stdout"})
        check(shell, f"wait {first} --require-complete --", (), {"--tail", "--brief", "--json"})
        check(shell, f"status {first} --", {"--brief", "--json"}, {"--tail", "--require-complete"})
        check(shell, f"cancel {first} --", {"--json"}, {"--brief", "--tail"})
        for action in ("status", "wait"):
            flags = {"--brief", "--json", "--tail", "--require-complete", "--save-stdout", "--many"}
            check(shell, f"{action} ", {first, second, third}, {"not-a-job", "aaaaaaaaaaaaaaaa"})
            check(shell, f"{action} {first} 0123", {second}, {first, third})
            pair = f"{action} {first} {second}"
            check(shell, pair + " ", {third}, {first, second})
            check(shell, pair + " --", {"--brief"}, flags - {"--brief"})
            check(shell, pair + " --brief ", (), {first, second, third} | flags)
            check(shell, f"{action} {first} {first} --", (), flags)
            check(shell, f"{action} {first} invalid --", (), flags)
            check(shell, f"{action} invalid --", (), flags)
            check(shell, f"{action} {first} --json ", (), {first, second, third} | flags)
        for action in ("result", "logs", "cancel"):
            check(shell, f"{action} {first} ", (), {first, second, third})
        full = " ".join(f"{n:016x}" for n in range(256))
        check(shell, f"status {full} ", (), {first, second, third})
        check(shell, f"status {full} --", {"--brief"}, {"--json"})
        check(shell, f"wait {full} {first} --", (), {"--brief"})
