"""Print per-thread token counts via the selected Codex CLI's native login.

Usage: python3 benchmarks/codex_usage.py --cli codex THREAD_UUID
Exit 1 means no thread counters were available. A null counter is incomplete.
"""
import json
import os
import selectors
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid


FIELDS = {
    "input_tokens": "inputTokens",
    "cached_input_tokens": "cachedInputTokens",
    "net_new_input_tokens": "netNewInputTokens",
    "output_tokens": "outputTokens",
    "total_tokens": "totalTokens",
}


def totals(result, thread):
    usage = result.get("threadUsage")
    if not isinstance(usage, dict) or usage.get("threadId") != thread:
        return {}
    groups = usage.get("groups")
    if not isinstance(groups, list) or not groups or not all(isinstance(g, dict) for g in groups):
        return {}
    counts = {}
    for key, field in FIELDS.items():
        values = [g.get(field) for g in groups]
        if all(type(v) is int and 0 <= v < 2**63 for v in values):
            counts[key] = sum(values)
    return counts


def messages(pipe):
    # Bound the entire exchange, including unrelated startup notifications.
    deadline = time.monotonic() + 70
    remaining = 4 * 1024 * 1024
    pending = bytearray()
    with selectors.DefaultSelector() as selector:
        selector.register(pipe, selectors.EVENT_READ)
        while remaining and time.monotonic() < deadline:
            if not selector.select(deadline - time.monotonic()):
                break
            data = os.read(pipe.fileno(), min(65536, remaining))
            if not data:
                break
            remaining -= len(data)
            pending.extend(data)
            while b"\n" in pending:
                line, _, pending = pending.partition(b"\n")
                message = json.loads(line)
                if isinstance(message, dict) and "method" not in message:
                    yield message
    raise ValueError("No response")


def exchange(server, thread):
    replies = messages(server.stdout)

    def send(message):
        server.stdin.write(json.dumps(message).encode("ascii") + b"\n")
        server.stdin.flush()

    def request(number, method, params):
        send({"id": number, "method": method, "params": params})
        for reply in replies:
            if type(reply.get("id")) is int and reply["id"] == number:
                if "error" in reply or not isinstance(reply.get("result"), dict):
                    raise ValueError("Request failed")
                return reply["result"]

    request(1, "initialize", {"clientInfo": {"name": "stratopass_usage", "version": "1"}})
    send({"method": "initialized"})
    result = request(2, "account/usage/read", {"threadId": thread})
    return totals(result, thread)


def read_usage(cli, thread):
    # Retain the wrapper name even when it is a symlink. Do
    # not forward API keys, CODEX_HOME, proxy settings, or project config.
    path = os.pathsep.join(d for d in os.get_exec_path() if os.path.isabs(d))
    executable = shutil.which(cli, path=path)
    if not executable:
        return {}
    env = {k: os.environ[k] for k in ("HOME", "USER", "LOGNAME", "XDG_RUNTIME_DIR") if k in os.environ}
    env.update(PATH=path, RUST_LOG="off")
    with tempfile.TemporaryDirectory(prefix="stratopass-usage-", dir="/tmp") as work:
        args = [os.path.abspath(executable), "app-server", "--stdio", "--log-dir", work,
                "--disable", "hooks", "--disable", "plugins", "--disable", "apps",
                "-c", "mcp_servers={}", "-c", "analytics.enabled=false",
                "-c", 'chatgpt_base_url="https://chatgpt.com/backend-api/"']
        with subprocess.Popen(args, cwd=work, env=env, start_new_session=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL) as server:
            try:
                return exchange(server, thread)
            finally:
                server.stdin.close()
                try:
                    server.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    os.killpg(server.pid, signal.SIGKILL)


def main(args):
    counts = {}
    try:
        if len(args) == 3 and args[0] == "--cli":
            thread = str(uuid.UUID(args[2]))
            if thread == args[2].lower():
                counts = read_usage(args[1], thread)
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
        # Never echo a protocol error, thread identifier, or server diagnostic.
        pass
    print(json.dumps({key: counts.get(key) for key in FIELDS}))
    return 0 if counts else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
