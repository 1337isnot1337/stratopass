"""Exercise shell completion offline without a CLI, accounts or providers."""
from pathlib import Path
import shutil
import subprocess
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
    result = subprocess.run([*shells[shell], *args], cwd=tmp, env={"HOME": tmp, "PATH": tmp},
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
    (Path(tmp) / "sample.bin").touch()
    for shell in shells:
        for action in ("run", "submit"):
            check(shell, action + " --account edge --", {"--stdin", "--python", "--script", "--wait-slot"})
            check(shell, action + " --python - --wait-slot 1 --", {"--stdin", "--account"},
                  {"--python", "--script", "--wait-slot", "--provider", "--workspace"})
            check(shell, action + " --stdin sample.bin --script - --provider local --",
                  {"--timeout"}, {"--stdin", "--python", "--script", "--wait-slot"})
            check(shell, action + " --account edge --wait-slot ", (), {"--stdin", "--python", "--wait-slot"})
            check(shell, action + " --stdin ", {"-", "sample.bin"})
            check(shell, action + " --stdin - --python ", {"sample.bin"}, {"-"})
        for action in ("status", "wait", "result"):
            check(shell, action + " 0123456789abcdef --", {"--brief", "--json"})
            check(shell, action + " 0123456789abcdef --brief --", (), {"--json", "--tail", "--require-complete"})
        check(shell, "logs 0123456789abcdef --", {"--tail"}, {"--brief"})
