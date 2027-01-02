"""Exercise the Grok adapter against a local stand-in for the Cloud Agents API."""
from base64 import b64encode
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time


cli = Path(sys.argv[1]).resolve()
curl = shutil.which("curl")
if not curl:
    print("curl not installed; skipping")
    sys.exit(0)

KEY = "crsr_private-key"
RUN = "run-00000000-0000-0000-0000-000000000001"
# Keep every flag the adapter chose and only redirect the fixed API host.
shim = f'''#!/bin/sh
[ "$1" = -q ] && [ -z "${{CURSOR_API_KEY+x}}" ] || exit 2
case "$*" in *{KEY}*) exit 2;; esac
[ "$MODE" = offline ] && exit 7
[ "$MODE" = tls ] && exit 60
count=$#
while [ $count -gt 1 ]; do
    arg=$1; shift; count=$((count - 1))
    [ "$arg" = =https ] && arg==http
    set -- "$@" "$arg"
done
case "$1" in https://api.cursor.com/v1/agents*|https://api.cursor.com/v1/models) ;; *) exit 2;; esac
exec "{curl}" "$@" "$API${{1#https://api.cursor.com}}"
'''


def compact(job, code, out):
    row = dict(job=job, exit=code, o=b64encode(out).decode(), od=0, e="", ed=0)
    row["h"] = b64encode(sha256("\n".join(map(str, row.values())).encode()).digest()).decode()
    return json.dumps(row, separators=(",", ":"))


class Api:
    def __init__(self, mode, root):
        self.mode, self.root = mode, root
        self.calls, self.request, self.receipt, self.polls = [], None, "", 0
        self.cancelled = False
        self.errors = []

    def run(self, status, **extra):
        return dict(id=RUN, agentId=self.request["agentId"], status=status, **extra)

    def agent(self):
        agent = self.request["agentId"]
        host = "evil.example" if self.mode == "fenced" else "cursor.com"
        return dict(id=agent, status="ACTIVE", env=dict(type="cloud"), latestRunId=RUN,
                    url=f"https://{host}/agents/{agent}")

    def handle(self, method, path, body):
        mode = self.mode
        self.calls.append(f"{method} {path}")
        if (method, path) == ("GET", "/v1/models"):
            fast, slow = [dict(id="fast", value="true")], [dict(id="fast", value="false")]
            return 200, dict(items=[dict(id="grok-4.7", aliases=["grok-latest"], variants=[
                dict(params=fast, isDefault=True), dict(params=slow)])])
        if (method, path) == ("POST", "/v1/agents"):
            assert self.request is None, "resubmitted"
            self.request = json.loads(body)
            assert re.fullmatch(r"bc-[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-8[0-9a-f]{3}-[0-9a-f]{12}",
                                self.request["agentId"])
            if mode.startswith("reject-"):
                _, status, code = mode.split("-")
                return int(status), dict(error=dict(code=code, message="private-detail"))
            if mode == "lost":
                return 500, dict(error=dict(code="internal_error", message="private-detail"))
            _, marker, packet = self.request["prompt"]["text"].partition("python3 -I - <<'PY'\n")
            packet, end, rest = packet.partition("\nPY\n")
            assert marker and end and not rest
            execute = lambda: subprocess.run([sys.executable, "-I", "-"], input=packet, text=True,
                                             capture_output=True, check=True, timeout=10,
                                             env=dict(os.environ, TMPDIR=str(self.root))).stdout
            self.receipt = execute()
            if mode == "repeat":
                assert execute() == self.receipt
            if mode == "unsaved":
                [guard] = self.root.glob("stratopass-*")
                assert not (guard / "r").exists()
                again = subprocess.run([sys.executable, "-I", "-"], input=packet, text=True,
                                       capture_output=True, timeout=5,
                                       env=dict(os.environ, TMPDIR=str(self.root)))
                assert again.returncode == 125 and not again.stdout, again
            if mode == "flaky":
                return 502, "private-detail"
            return 201, dict(agent=self.agent(), run=self.run("CREATING"))
        if mode == "lost":
            return 404, dict(error=dict(code="agent_not_found", message="private-detail"))
        base = "/v1/agents/" + self.request["agentId"]
        assert path.startswith(base), path
        tail = path[len(base):]
        if (method, tail) == ("GET", ""):
            if self.calls.count(f"GET {path}") == 1:
                return 503, "private-detail"
            return 200, self.agent()
        if (method, tail) == ("POST", "/archive"):
            return 200, dict(id=self.request["agentId"])
        if (method, tail) == ("POST", f"/runs/{RUN}/cancel"):
            if self.calls.count(f"POST {path}") == 1:
                return 503, "private-detail"
            self.cancelled = True
            return 200, dict(id=RUN)
        if tail == f"/usage?runId={RUN}":
            if mode == "fenced":
                return 403, dict(error=dict(code="feature_unavailable", message="private-detail"))
            return 200, dict(totalUsage=dict(inputTokens=10, outputTokens=5, cacheWriteTokens=2,
                                             cacheReadTokens=30, totalTokens=47), runs=[])
        job = json.loads(self.receipt)["job"]
        if tail == f"/runs/{RUN}/stream":
            output = "private-detail ]\n" + self.receipt
            if mode == "no-receipt":
                output = "private-detail"
            if mode == "conflict":
                output += compact(job, 9, b"other") + "\n"
            event = dict(callId="c1", name="run_terminal_cmd", status="completed",
                         args=dict(command=compact(job, 8, b"argument")),
                         result=dict(success=dict(stdout=output)))
            return 200, (f'event: status\ndata: {{"runId":"{RUN}","status":"FINISHED"}}\n\n'
                         f"id: 1-0\nevent: tool_call\ndata: {json.dumps(event)}\n\nevent: done\ndata: {{}}\n\n")
        assert (method, tail) == ("GET", f"/runs/{RUN}"), tail
        self.polls += 1
        if mode == "cancel":
            return 200, self.run("CANCELLED" if self.cancelled else "RUNNING")
        if mode == "flaky" and self.polls == 1:
            return 503, "private-detail"
        if mode == "flaky" and self.polls == 2:
            return 200, self.run("WAITING_FOR_BACKGROUND_WORK")
        if mode == "wrong-run":
            return 200, dict(self.run("FINISHED", result=self.receipt), id="run-other")
        if mode == "error":
            return 200, self.run("ERROR")
        result = self.receipt
        if mode == "fenced":
            result = "Here it is:\n```json\n" + result + "```"
        elif mode in ("garbled", "conflict"):
            result = json.dumps(dict(json.loads(result), exit=99))
        elif mode == "no-receipt":
            result = "private-detail"
        return 200, self.run("FINISHED", result=result)


api = None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def serve(self):
        try:
            assert self.headers["Authorization"] == "Bearer " + KEY
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if body:
                assert self.headers["Content-Type"] == "application/json"
            elif self.command == "POST":
                assert self.headers["Content-Length"] == "0" and not self.headers["Content-Type"]
            status, reply = api.handle(self.command, self.path, body)
        except Exception as error:
            api.errors.append(repr(error))
            status, reply = 400, {}
        data = (reply if isinstance(reply, str) else json.dumps(reply)).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = serve


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()


class Case:
    def __init__(self, root, mode="ok"):
        global api
        self.root = Path(root)
        self.store = self.root / "state"
        api = self.api = Api(mode, self.root)
        (self.root / "curl").write_text(shim)
        (self.root / "curl").chmod(0o700)
        self.env = dict(HOME=root, PATH=root, STRATO_STATE=str(self.store), MODE=mode,
                        API=f"http://127.0.0.1:{server.server_port}", CURSOR_API_KEY=KEY)

    def cli(self, *args, data=None):
        result = subprocess.run([cli, "run", "--provider", "grok", *args] if args[0].startswith("-")
                                else [cli, *args], env=self.env, cwd=self.root, input=data,
                                stdin=subprocess.DEVNULL if data is None else None,
                                capture_output=True, timeout=30)
        assert not self.api.errors, self.api.errors
        return result

    def job(self):
        [job] = json.loads(self.cli("list", "--json").stdout)
        saved = b"".join(p.read_bytes() for p in self.store.rglob("*") if p.is_file())
        assert b"private-" not in saved and not list(self.store.rglob("script")), saved
        return job


def check(mode, state, code=None, *options, command=("/bin/echo", "ok"), out=b"ok\n", err=b"", data=None):
    with tempfile.TemporaryDirectory() as tmp:
        case = Case(tmp, mode)
        result = case.cli(*options, "--", *command, data=data)
        job = case.job()
        assert (job["state"], job["exit"]) == (state, code), (mode, job, result)
        assert b"private-" not in result.stdout + result.stderr
        calls = case.api.calls
        assert calls.count("POST /v1/agents") == (mode not in ("offline", "tls")), calls
        if state == "blocked":
            assert result.returncode == 125 and "remote_id" not in job and len(calls) <= 1, job
            return job
        agent = case.api.request["agentId"]
        assert job["remote_id"] == agent and job["url"] == "https://cursor.com/agents/" + agent, job
        assert job["tail"] == 512 and job["mode"] == "agent"
        if mode not in ("lost", "wrong-run"):
            assert calls[-1] == f"POST /v1/agents/{agent}/archive", calls
        if state == "unknown":
            assert result.returncode == 125 and job["url"].encode() in result.stderr, result
            if mode == "no-receipt":
                health = json.loads(case.cli("health", "--json").stdout)
                assert health["reason_counts"]["receipt_unconfirmed"] == 1, health
                assert case.cli("collect", job["id"], "-", data=case.api.receipt.encode()).returncode == 0
            return job
        assert (result.returncode, result.stdout, result.stderr) == (code, out, err), (mode, result)
        return case.api.request, job


# Invalid input and missing credentials never reach the API.
with tempfile.TemporaryDirectory() as tmp:
    case = Case(tmp)
    for bad in ("http://github.com/a/b", "https://user:pw@github.com/a/b", "https://github.com",
                "https://github.com/", "-x", "a\nb"):
        assert case.cli("--env", bad, "--dry-run", "--", "true").returncode == 125, bad
    assert b"UTF-8" in case.cli("--", b"x\xff").stderr
    assert case.cli("--dry-run", "--env", "https://github.com/a/b", "--", "true").returncode == 0
    key = case.root / ".config/stratopass/grok-api-key"
    key.parent.mkdir(parents=True)
    del case.env["CURSOR_API_KEY"]
    result = case.cli("--json", "--", "true")
    assert "No Grok API key" in json.loads(result.stdout)["message"], result
    key.write_text(KEY + "\n")
    key.chmod(0o644)
    assert "Unusable" in json.loads(case.cli("--json", "--", "true").stdout)["message"]
    case.env["CURSOR_API_KEY"] = 'bad"key'
    assert "Unusable" in json.loads(case.cli("--json", "--", "true").stdout)["message"]
    del case.env["CURSOR_API_KEY"]
    assert not case.api.calls
    key.chmod(0o600)
    for bad in ("grok-4.7,", "grok-4.7,fast", "grok-4.7,,fast=true", "grok-4.7,fast="):
        case.env["STRATO_GROK_MODEL"] = bad
        assert "Invalid STRATO_GROK_MODEL" in json.loads(case.cli("--json", "--", "true").stdout)["message"], bad
    assert not case.api.calls
    case.env["STRATO_GROK_MODEL"] = "grok-latest"
    result = case.cli("--env", "Release workspace", "--", "/bin/echo", "ok")
    assert result.stdout == b"ok\n", result
    assert case.api.request["model"] == dict(id="grok-latest", params=[dict(id="fast", value="false")])
    assert case.api.request["env"] == dict(type="cloud", name="Release workspace")

with tempfile.TemporaryDirectory() as tmp:
    case = Case(tmp)
    case.env["STRATO_GROK_MODEL"] = "grok-4.7,fast=true,effort=low"
    assert case.cli("--", "/bin/echo", "ok").stdout == b"ok\n"
    assert case.api.request["model"] == dict(id="grok-4.7", params=[dict(id="fast", value="true"),
                                                                    dict(id="effort", value="low")])
    assert "GET /v1/models" not in case.api.calls

for mode, expected in (("offline", "Could not reach"), ("tls", "Could not reach"), ("reject-401-unauthorized", "API key"),
                       ("reject-403-plan_required", "plan"), ("reject-400-repository_required", "--env"),
                       ("reject-400-validation_error", "HTTP 400")):
    assert expected in check(mode, "blocked")["message"], mode

request, job = check("ok", "done", 0, "--stdin", "-", command=("/bin/cat",), out=b"\0\xff", data=b"\0\xff")
assert request["model"] == dict(id="composer-2.5", params=[dict(id="fast", value="false")])
assert "repos" not in request and "env" not in request and job["id"] in request["name"]
assert job["usage"] == dict(input_tokens=42, cached_input_tokens=30, cache_write_input_tokens=2,
                            output_tokens=5, total_tokens=47)
request, job = check("fenced", "done", 0, "--env", "https://github.com/owner/repo")
assert request["repos"] == [dict(url="https://github.com/owner/repo")] and request["autoCreatePR"] is False
assert "usage" not in job
check("repeat", "failed", 7, "--script", "-", command=("a b",), out=b"a b", err=b"e",
      data=b'# private-script\n[ -e "$TMPDIR/ran" ] && exit 1\n: > "$TMPDIR/ran"\n'
           b'printf "%s" "$1"; printf e >&2; exit 7\n')
block = "import glob,os;os.mkdir(glob.glob(os.environ['TMPDIR']+'/stratopass-*')[0]+'/t');print('ok')"
check("unsaved", "done", 0, command=(sys.executable, "-c", block))
for mode in ("garbled", "error", "flaky"):
    check(mode, "done", 0)
for mode in ("no-receipt", "conflict", "wrong-run", "lost"):
    check(mode, "unknown")

with tempfile.TemporaryDirectory() as tmp:
    case = Case(tmp, "cancel")
    assert case.cli("accounts", "add", "grok1", "--provider", "grok",
                    "--env", "https://github.com/owner/repo").returncode == 0
    job_id = json.loads(case.cli("submit", "--account", "grok1", "--json", "--", "/bin/echo", "ok").stdout)["id"]
    deadline = time.monotonic() + 15
    while not case.api.polls and time.monotonic() < deadline:
        time.sleep(0.05)
    assert case.cli("cancel", job_id).returncode == 0
    assert case.cli("wait", job_id).returncode == 130
    job = case.job()
    assert job["state"] == "cancelled" and job["account"] == "grok1" and case.api.cancelled, job
    assert case.api.calls[-1].endswith("/archive")
server.shutdown()
