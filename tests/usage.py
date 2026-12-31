"""Offline, read-only Codex app-server protocol and redaction checks."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile


helper = Path(__file__).resolve().parents[1] / "benchmarks" / "codex_usage.py"
thread = "12345678-aaaa-4000-8000-0123456789ab"
missing = dict(input_tokens=None, cached_input_tokens=None, net_new_input_tokens=None,
               output_tokens=None, total_tokens=None)
server = r'''
import json, os, sys
from pathlib import Path

root = Path(__file__).parent
(root / "called").touch()
assert Path.cwd() != root
assert not ({"CODEX_HOME", "OPENAI_API_KEY", "CODEX_ACCESS_TOKEN", "PYTHONPATH",
             "OPENAI_BASE_URL", "HTTPS_PROXY"} & os.environ.keys())
assert sys.argv[1:3] == ["app-server", "--stdio"]
mode = (root / "mode").read_text()

def send(obj):
    print(json.dumps(obj), flush=True)

init = json.loads(input())
assert init["method"] == "initialize" and init["params"]["clientInfo"]["name"]
send({"id": init["id"], "result": {"userAgent": "private", "codexHome": "/private"}})
assert json.loads(input())["method"] == "initialized"
request = json.loads(input())
assert request["method"] == "account/usage/read"
thread = "12345678-aaaa-4000-8000-0123456789ab"
assert request["params"] == {"threadId": thread}
print("private diagnostics", file=sys.stderr)
send({"method": "private", "params": {"threadId": thread}})
send({"id": 9999, "result": {"private": 12}})
groups = [
    dict(model="private", netNewInputTokens=30, inputTokens=50, cachedInputTokens=20,
         outputTokens=12, totalTokens=62),
    dict(model="private", netNewInputTokens=8, inputTokens=8, cachedInputTokens=0,
         outputTokens=1, totalTokens=9),
]
usage = {"threadId": thread, "groups": groups}
if mode == "partial":
    groups[0]["cachedInputTokens"] = None
    groups[1].pop("netNewInputTokens")
    groups[0]["totalTokens"] = True
elif mode == "zero":
    usage["groups"] = [dict(inputTokens=0, cachedInputTokens=0, netNewInputTokens=0,
                            outputTokens=0, totalTokens=0)]
elif mode == "wrong":
    usage["threadId"] = "unrelated"
elif mode == "absent":
    usage = None
elif mode == "empty":
    usage["groups"] = []
elif mode == "error":
    send({"id": request["id"], "error": {"message": "private"}})
    sys.exit()
send({"id": request["id"], "result": {"summary": {"lifetimeTokens": 99999},
                                      "threadUsage": usage}})
'''


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    cli = root / "custom-codex"
    cli.write_text("#!" + sys.executable + " -I\n" + server)
    cli.chmod(0o700)
    env = dict(HOME=tmp, PATH=tmp, CODEX_HOME="private", OPENAI_API_KEY="private",
               CODEX_ACCESS_TOKEN="private", OPENAI_BASE_URL="private",
               HTTPS_PROXY="private", PYTHONPATH="private")

    def check(mode, expected, target=thread):
        (root / "mode").write_text(mode)
        result = subprocess.run([sys.executable, "-I", helper, "--cli", "custom-codex", target],
                                env=env, cwd=root, capture_output=True, timeout=6)
        assert not result.stderr and b"private" not in result.stdout, mode
        assert json.loads(result.stdout) == expected, mode
        assert (result.returncode == 0) == (expected != missing), mode

    check("invalid", missing, "private")
    assert not (root / "called").exists()
    check("ok", dict(input_tokens=58, cached_input_tokens=20, net_new_input_tokens=38,
                     output_tokens=13, total_tokens=71))
    check("partial", dict(missing, input_tokens=58, output_tokens=13))
    check("zero", dict.fromkeys(missing, 0))
    for case in ("absent", "wrong", "empty", "error"):
        check(case, missing)
