# /// script
# requires-python = ">=3.10"
# dependencies = ["mcp>=1.12,<2"]
# ///
"""Build through MCP twice using make and a C compiler. Storage is local unless --remote is given."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def check(cli, remote, root):
    cwd = root / "demo"
    cwd.mkdir()
    (cwd / "demo.c").write_text('#include <stdio.h>\nint main(void){ puts("cache demo"); return 0; }\n')
    (cwd / "Makefile").write_text(
        "all: target/demo\n\t@./target/demo\ntarget/demo: demo.c\n"
        "\t@echo compiling\n\t@mkdir -p target\n\t@cc -o $@ $<\n")
    env = dict(PATH=os.environ["PATH"], STRATO_STATE=str(root / "state"), HOME=os.environ["HOME"])
    if remote is None:
        remote = "fixture"
        env.update(RCLONE_CONFIG=os.devnull, RCLONE_CONFIG_FIXTURE_TYPE="alias",
                   RCLONE_CONFIG_FIXTURE_REMOTE=str(root / "storage"))
    elif "RCLONE_CONFIG" in os.environ:
        env["RCLONE_CONFIG"] = os.environ["RCLONE_CONFIG"]

    server = Path(__file__).resolve().parents[2] / "scripts" / "cache_mcp.py"
    key = "test-mcp-" + secrets.token_hex(16)
    item = f"{remote}:StratoPass/cache-v1/{key}.tar.gz"
    print("Disposable object:", item, flush=True)
    params = StdioServerParameters(
        command=sys.executable, env=env,
        args=["-I", str(server), "--cli", str(cli), "--local", "--cwd", str(cwd),
              "--cache", f"{remote}:{key}:target", "--", "make"])
    created = False
    try:
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tool, = (await session.list_tools()).tools
                assert tool.name == "run_cached_build" and not tool.inputSchema["properties"]
                for fresh in (False, True):
                    if fresh:
                        shutil.rmtree(cwd / "target")
                    result = await session.call_tool(tool.name, {})
                    assert not result.isError, result
                    job = json.loads(result.content[0].text)
                    assert set(job) == {"id", "state", "exit"} and job["exit"] == 0, job
                    log = subprocess.run([cli, "logs", job["id"]], env=env, capture_output=True,
                                         check=True, timeout=10)
                    created |= b"cache: miss" in log.stderr and b"cache: saved" in log.stderr
                    assert (b"cache: restored" if fresh else b"cache: miss") in log.stderr, log
                    assert b"cache: saved" in log.stderr, log
                    assert log.stdout == (b"cache demo\n" if fresh else b"compiling\ncache demo\n"), log
                    print("Restored and ran without compiling" if fresh else "Compiled and saved", flush=True)
    finally:
        if created:
            subprocess.run(["rclone", "deletefile", "--ask-password=false", "--", item],
                           env=env, check=True, timeout=90)
            print("Removed disposable object")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cli", type=Path)
    parser.add_argument("--remote", help="use a live rclone remote, without colon")
    args = parser.parse_args()
    if args.remote is not None and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", args.remote):
        parser.error("expected a named remote")
    with tempfile.TemporaryDirectory() as tmp:
        asyncio.run(check(args.cli.resolve(strict=True), args.remote, Path(tmp)))
