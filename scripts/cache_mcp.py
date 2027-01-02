# /// script
# requires-python = ">=3.10"
# dependencies = ["mcp>=1.12,<2"]
# ///
"""Optional stdio MCP server for one operator-configured StratoPass build."""
import argparse
import json
import subprocess

from mcp.server.fastmcp import FastMCP


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--cli", default="stratopass")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--account")
    target.add_argument("--local", action="store_true")
    parser.add_argument("--cwd", required=True)
    parser.add_argument("--cache", required=True, metavar="REMOTE:KEY:DIR")
    parser.add_argument("--timeout", type=int, default=900)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if len(args.command) < 2 or args.command[0] != "--":
        parser.error("expected -- PROGRAM [ARG ...]")

    selector = ["--provider", "local"] if args.local else ["--account", args.account, "--capture", "4096"]
    command = [args.cli, "run", "--json", *selector, "--cwd", args.cwd, "--cache", args.cache,
               "--timeout", str(args.timeout), *args.command]
    server = FastMCP("StratoPass build cache")

    @server.tool()
    def run_cached_build() -> dict:
        """Run the configured build once. Return job ID, state and exit code without build logs."""
        result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True)
        try:
            job = json.loads(result.stdout)
            return {field: job[field] for field in ("id", "state", "exit")}
        except (ValueError, KeyError, TypeError):
            raise RuntimeError("No job result. Check stratopass list before retrying.") from None

    server.run(transport="stdio")


if __name__ == "__main__":
    main()
