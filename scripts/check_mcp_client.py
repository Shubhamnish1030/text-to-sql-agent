"""Try the MCP server with the official MCP Python client.

    pip install mcp                      # not in requirements.txt, only this script needs it
    python scripts/check_mcp_client.py

The tests in tests/test_mcp_server.py speak JSON-RPC to the server by hand, so they
can only show that the server does what this project thinks the protocol says. This
script starts the server the way a real client does and uses the client library
that other MCP programs are built on.

It exits with 1 if any step does not behave as expected.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

try:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
except ImportError:
    sys.exit("This script needs the MCP client library: pip install mcp")

REPO = Path(__file__).resolve().parent.parent

EXPECTED_TOOLS = ["list_tables", "find_tables", "describe_table", "sample_rows", "run_query", "explain_query"]

# (tool, arguments, should the call be an error?, text the result must contain)
CALLS = [
    ("list_tables", {}, False, "Track"),
    ("find_tables", {"question": "which artist has the most albums"}, False, "Artist"),
    ("describe_table", {"table": "Album"}, False, "ArtistId"),
    ("sample_rows", {"table": "Artist"}, False, "AC/DC"),
    ("run_query", {"sql": "SELECT COUNT(*) AS n FROM Track"}, False, "3503"),
    ("explain_query", {"sql": "SELECT * FROM Track WHERE AlbumId = 1"}, False, "Track"),
    ("run_query", {"sql": "DELETE FROM Track"}, True, "Only SELECT"),
    ("run_query", {}, True, "missing a required argument"),
    ("describe_table", {"table": "NoSuchTable"}, True, "Unknown table"),
]


def is_error(result) -> bool:
    # The field is is_error in version 2 of the library (the one this was tried with)
    # and isError in version 1.
    return bool(getattr(result, "is_error", getattr(result, "isError", False)))


async def check() -> list[str]:
    problems: list[str] = []
    server = StdioServerParameters(command=sys.executable, args=["-m", "t2s.mcp_server"], cwd=str(REPO))
    async with stdio_client(server) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            await session.send_ping()

            names = [tool.name for tool in (await session.list_tools()).tools]
            if names != EXPECTED_TOOLS:
                problems.append(f"tools/list returned {names}")

            for tool, arguments, want_error, want_text in CALLS:
                result = await session.call_tool(tool, arguments)
                text = " ".join(getattr(part, "text", "") for part in result.content)
                ok = is_error(result) == want_error and want_text in text
                print(f"{'ok  ' if ok else 'FAIL'} {tool} {arguments}")
                if not ok:
                    problems.append(f"{tool} {arguments}: error={is_error(result)}, text={text[:200]!r}")

            # Writes are refused, so the table must be as it was.
            result = await session.call_tool("run_query", {"sql": "SELECT COUNT(*) AS n FROM Track"})
            if "3503" not in " ".join(getattr(part, "text", "") for part in result.content):
                problems.append("the Track table changed after the refused DELETE")
    return problems


def main() -> int:
    problems = asyncio.run(check())
    for problem in problems:
        print("problem:", problem)
    print("MCP client check:", "failed" if problems else "passed")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
