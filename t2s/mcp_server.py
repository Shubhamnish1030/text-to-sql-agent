"""A Model Context Protocol (MCP) server for the read-only database tools.

    python -m t2s.mcp_server                      # the Chinook demo database
    python -m t2s.mcp_server --db path/to/your.db
    python -m t2s.mcp_server --db postgresql+psycopg://analyst:pw@host/shop

An MCP client (Claude Desktop, Claude Code, an IDE) starts this program and
talks to it over stdin and stdout. The client's own model then explores the
schema and runs read-only queries with the same tools the agent uses.

MCP messages are JSON-RPC 2.0. This module is written with the standard library
only, in the same spirit as the hand-written agent loop: every step is visible.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import sys
from typing import Any, Callable, TextIO

from .db import DEFAULT_MAX_ROWS, DEFAULT_TIMEOUT_S, UnsafeQueryError
from .retrieval import suggest_tables
from .tools import TOOLS, ToolError, execute_tool

# JSON-RPC 2.0 error codes
PARSE_ERROR = -32700       # the text is not JSON
INVALID_REQUEST = -32600   # JSON, but not a JSON-RPC message
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603


# MCP protocol revisions this server can speak, newest first.
PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
SERVER_NAME = "t2s"
SERVER_VERSION = "0.1.0"


# final_answer is how the agent loop ends a conversation. An MCP client has its
# own model writing the answer, so only the database tools are offered.
MCP_TOOL_NAMES = ("list_tables", "find_tables", "describe_table", "sample_rows", "run_query", "explain_query")

# Offered over MCP only. The agent can be given the same suggestion up front (hint_tables).
FIND_TABLES_TOOL = {
    "name": "find_tables",
    "description": (
        "Suggest which tables a question is about, by matching its words to table and column names, "
        "plus the tables needed to join them. Useful when list_tables is long. "
        "The result is a guess: an empty result does not mean no table fits."
    ),
    "input_schema": {
        "type": "object",
        "properties": {"question": {"type": "string", "description": "The question in plain language."}},
        "required": ["question"],
        "additionalProperties": False,
    },
}


# Also MCP only: a way to look at a query's cost before paying it.
EXPLAIN_QUERY_TOOL = {
    "name": "explain_query",
    "description": (
        "Show how the database would run a SELECT query (its query plan) without running it. "
        "Use it to check whether a query reads whole tables before running it on a large database."
    ),
    "input_schema": {
        "type": "object",
        "properties": {"sql": {"type": "string", "description": "A single SELECT or WITH ... SELECT statement."}},
        "required": ["sql"],
        "additionalProperties": False,
    },
}


def _definitions() -> dict[str, dict[str, Any]]:
    """Every tool this server knows, by name, in the Claude API's shape."""
    return {
        **{tool["name"]: tool for tool in TOOLS},
        "find_tables": FIND_TABLES_TOOL,
        "explain_query": EXPLAIN_QUERY_TOOL,
    }


# Shown by clients in their tool lists and permission prompts.
TOOL_TITLES = {
    "list_tables": "List tables",
    "find_tables": "Find tables for a question",
    "describe_table": "Describe a table",
    "sample_rows": "Show sample rows",
    "run_query": "Run a read-only SQL query",
    "explain_query": "Show a query's plan",
}
# Hints for the client: no tool changes anything, calling one twice does no
# harm, and none of them reaches beyond the one database.
TOOL_ANNOTATIONS = {"readOnlyHint": True, "idempotentHint": True, "openWorldHint": False}

DEFAULT_SAMPLE_ROWS = 3

# The tools that return rows also return them as data (structuredContent), so a
# client does not have to parse the text table.
ROWS_SCHEMA = {
    "type": "object",
    "properties": {
        "columns": {"type": "array", "items": {"type": "string"}},
        "rows": {"type": "array", "items": {"type": "array"}},
        "truncated": {"type": "boolean", "description": "True if the row cap cut rows off."},
    },
    "required": ["columns", "rows", "truncated"],
}


def mcp_tools() -> list[dict[str, Any]]:
    """The database tools in the shape MCP's tools/list wants.

    They are the agent's own definitions from ``tools.py`` (plus find_tables and explain_query). The Claude API
    calls the schema ``input_schema``; MCP calls it ``inputSchema`` and has no
    ``strict`` flag. One thing differs: strict schemas cannot have optional
    arguments, MCP schemas can, so ``limit`` of sample_rows is optional here.
    """
    by_name = _definitions()
    tools = []
    for name in MCP_TOOL_NAMES:
        schema = copy.deepcopy(by_name[name]["input_schema"])  # never edit the agent's own schema
        if name == "sample_rows":
            schema["required"] = ["table"]
            schema["properties"]["limit"]["description"] += f" Default {DEFAULT_SAMPLE_ROWS}."
        tool = {
            "name": name,
            "description": by_name[name]["description"],
            "inputSchema": schema,
            "annotations": {"title": TOOL_TITLES[name], **TOOL_ANNOTATIONS},
        }
        if name in ("sample_rows", "run_query"):
            tool["outputSchema"] = ROWS_SCHEMA
        tools.append(tool)
    return tools


_JSON_TYPES = {"string": (str, "a string"), "integer": (int, "a whole number")}


def argument_problem(name: str, arguments: dict[str, Any]) -> str | None:
    """What is wrong with the arguments of a call to tool ``name``, or None if they fit its schema.

    The Claude API checks arguments against the schema before the agent sees
    them (``strict``). An MCP client may send anything, so the names and types
    are checked here. Missing arguments are left to ``execute_tool``.
    """
    properties = _definitions()[name]["input_schema"]["properties"]
    unknown = [key for key in arguments if key not in properties]
    if unknown:
        return f"Tool '{name}' has no argument named: {', '.join(unknown)}"
    for key, value in arguments.items():
        python_type, words = _JSON_TYPES[properties[key]["type"]]
        # bool is a subclass of int in Python, but true is not a number in JSON
        if isinstance(value, bool) or not isinstance(value, python_type):
            return f"Argument '{key}' of tool '{name}' must be {words}, got {json.dumps(value, default=str)}"
    return None


class RpcError(Exception):
    """A failure that goes back to the client as a JSON-RPC error."""

    def __init__(self, code: int, message: str, request_id: Any = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.request_id = request_id  # None when the id could not be read


def result_response(request_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    """The JSON-RPC message that answers request ``request_id`` with a result."""
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def error_response(request_id: Any, code: int, message: str) -> dict[str, Any]:
    """The JSON-RPC message that answers request ``request_id`` with an error."""
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def parse_message(line: str) -> dict[str, Any]:
    """Turn one line of input into a JSON-RPC message, or raise RpcError.

    A message is a request (it has ``method`` and ``id``), a notification
    (``method`` but no ``id``) or a response (``result`` or ``error``).
    """
    try:
        message = json.loads(line)
    except ValueError as e:
        raise RpcError(PARSE_ERROR, f"Parse error: {e}") from e
    if not isinstance(message, dict):
        raise RpcError(INVALID_REQUEST, "Invalid request: a message must be a JSON object.")

    request_id = message.get("id")
    # An id is a string or a number; True and False are numbers to Python but not to JSON-RPC.
    if isinstance(request_id, bool) or not isinstance(request_id, (str, int, float, type(None))):
        raise RpcError(INVALID_REQUEST, "Invalid request: 'id' must be a string or a number.")
    if message.get("jsonrpc") != "2.0":
        raise RpcError(INVALID_REQUEST, "Invalid request: 'jsonrpc' must be \"2.0\".", request_id)
    if "method" in message:
        if "id" in message and request_id is None:
            # Plain JSON-RPC puts up with a null id; MCP does not.
            raise RpcError(INVALID_REQUEST, "Invalid request: 'id' must not be null.")
        if not isinstance(message["method"], str):
            raise RpcError(INVALID_REQUEST, "Invalid request: 'method' must be a string.", request_id)
        if "params" in message and not isinstance(message["params"], (dict, list)):
            raise RpcError(INVALID_REQUEST, "Invalid request: 'params' must be an object or an array.", request_id)
    elif "result" not in message and "error" not in message:
        raise RpcError(INVALID_REQUEST, "Invalid request: a message needs a 'method'.", request_id)
    return message


class McpServer:
    """Answers MCP requests about one database.

    ``handle_line`` takes one line of JSON and returns the line to send back,
    or None when nothing is to be sent. The server never talks first.
    """

    def __init__(self, db, max_rows: int = DEFAULT_MAX_ROWS):
        self.db = db  # Database (SQLite) or ServerDatabase (Postgres/MySQL)
        self.max_rows = max_rows
        self._methods: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "initialize": self._initialize,
            "ping": self._ping,
            "tools/call": self._tools_call,
            "tools/list": self._tools_list,
        }

    def handle_line(self, line: str) -> str | None:
        """Answer one line of input. Bad input gets an error reply, it never raises."""
        try:
            reply = self.handle(parse_message(line))
        except RpcError as e:
            reply = error_response(e.request_id, e.code, e.message)
        if reply is None:
            return None
        # default=str covers values JSON has no type for (dates, decimals, bytes).
        return json.dumps(reply, default=str)

    def handle(self, message: dict[str, Any]) -> dict[str, Any] | None:
        """Answer one parsed message. Returns None for notifications and responses."""
        if "method" not in message:
            return None  # a response; this server sends no requests, so there is nothing to match it to
        if "id" not in message:
            return None  # a notification never gets a reply, not even an error
        request_id, method = message["id"], message["method"]
        handler = self._methods.get(method)
        if handler is None:
            return error_response(request_id, METHOD_NOT_FOUND, f"Method not found: {method}")
        params = message.get("params", {})
        if not isinstance(params, dict):
            return error_response(request_id, INVALID_PARAMS, "Invalid params: 'params' must be an object.")
        try:
            return result_response(request_id, handler(params))
        except RpcError as e:
            return error_response(request_id, e.code, e.message)
        except Exception as e:
            # A bug or a lost database connection must not take the server down:
            # the client would only see a closed pipe. stderr is the log, stdout
            # carries nothing but protocol messages.
            print(f"t2s mcp: {method} failed: {type(e).__name__}: {e}", file=sys.stderr)
            return error_response(request_id, INTERNAL_ERROR, f"Internal error: {type(e).__name__}: {e}")

    def _initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        """The handshake: agree on a protocol version and say what this server offers."""
        requested = params.get("protocolVersion")
        if not isinstance(requested, str):
            raise RpcError(INVALID_PARAMS, "Invalid params: 'protocolVersion' must be a string.")
        # Echo the client's version when we know it; otherwise offer our newest
        # and let the client decide whether it can go on.
        version = requested if requested in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
        dialect = getattr(self.db, "dialect_label", "SQLite")
        return {
            "protocolVersion": version,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": (
                f"Read-only access to the {dialect} database {self.db.label}. "
                "Call list_tables first, describe_table for the tables you need, "
                f"then run_query with a single SELECT in the {dialect} dialect. Writes are refused."
            ),
        }

    def _ping(self, params: dict[str, Any]) -> dict[str, Any]:
        return {}

    def _tools_list(self, params: dict[str, Any]) -> dict[str, Any]:
        # The list is short, so it is never split into pages and there is no nextCursor.
        return {"tools": mcp_tools()}

    def _tools_call(self, params: dict[str, Any]) -> dict[str, Any]:
        """Run one tool and return what it printed.

        A request for a tool that does not exist is a protocol error. A tool
        that fails (unknown table, bad SQL, a refused write) is a normal result
        with ``isError`` set, so the client's model sees the message and can
        try again, the same way the agent loop feeds errors back.
        """
        name = params.get("name")
        if not isinstance(name, str):
            raise RpcError(INVALID_PARAMS, "Invalid params: 'name' must be a string.")
        if name not in MCP_TOOL_NAMES:
            raise RpcError(INVALID_PARAMS, f"Unknown tool: {name}")
        arguments = params.get("arguments", {})
        if not isinstance(arguments, dict):
            raise RpcError(INVALID_PARAMS, "Invalid params: 'arguments' must be an object.")
        problem = argument_problem(name, arguments)
        if problem:
            return {"content": [{"type": "text", "text": f"Error: {problem}"}], "isError": True}
        if name == "find_tables":
            return self._find_tables(arguments)
        if name == "explain_query":
            return self._explain_query(arguments)
        if name == "sample_rows":
            arguments = {"limit": DEFAULT_SAMPLE_ROWS, **arguments}
        try:
            text, result = execute_tool(self.db, name, arguments, max_rows=self.max_rows)
        except ToolError as e:
            return {"content": [{"type": "text", "text": f"Error: {e}"}], "isError": True}
        reply: dict[str, Any] = {"content": [{"type": "text", "text": text}], "isError": False}
        if result is not None:
            # The text shows the first 50 rows; the data has every row up to the cap.
            reply["structuredContent"] = {
                "columns": result.columns,
                "rows": [list(row) for row in result.rows],
                "truncated": result.truncated,
            }
        return reply

    def _find_tables(self, arguments: dict[str, Any]) -> dict[str, Any]:
        if "question" not in arguments:
            text = "Error: Tool 'find_tables' is missing a required argument: question"
            return {"content": [{"type": "text", "text": text}], "isError": True}
        matched, joins = suggest_tables(self.db, arguments["question"])
        if not matched:
            text = "No table or column name shares a word with the question. Use list_tables to see what exists."
        else:
            text = f"Tables that match the question: {', '.join(matched)}"
            if joins:
                text += f"\nTables needed to join them: {', '.join(joins)}"
        return {"content": [{"type": "text", "text": text}], "isError": False}

    def _explain_query(self, arguments: dict[str, Any]) -> dict[str, Any]:
        if "sql" not in arguments:
            text, failed = "Error: Tool 'explain_query' is missing a required argument: sql", True
        else:
            try:
                text, failed = self.db.explain(arguments["sql"]), False
            except (UnsafeQueryError, TimeoutError) as e:
                text, failed = f"Error: {e}", True
            except Exception as e:  # the database's own error: a syntax mistake, an unknown table, ...
                text, failed = f"Error: {type(e).__name__}: {e}", True
        return {"content": [{"type": "text", "text": text}], "isError": failed}


def serve(server: McpServer, stdin: TextIO, stdout: TextIO) -> None:
    """Answer requests from ``stdin`` on ``stdout`` until the input ends.

    This is MCP's stdio transport: one JSON message per line, in both
    directions. Every reply is flushed at once, because the client is waiting
    for it on a pipe.
    """
    for line in stdin:
        if not line.strip():
            continue  # a blank line between messages is not a message
        reply = server.handle_line(line)
        if reply is not None:
            stdout.write(reply + "\n")
            stdout.flush()


def main(argv: list[str] | None = None) -> int:
    # Imported here so that using McpServer from Python does not pull in the CLI.
    from .__main__ import DEFAULT_DB, _positive_int, _positive_seconds, open_or_exit

    p = argparse.ArgumentParser(
        prog="python -m t2s.mcp_server",
        description="Serve read-only database tools to an MCP client over stdin/stdout.",
    )
    p.add_argument(
        "--db",
        default=os.environ.get("T2S_DB", str(DEFAULT_DB)),
        help="SQLite file path, or a URL like postgresql+psycopg://user:pw@host/db or "
        "mysql+pymysql://user:pw@host/db (default: $T2S_DB or the Chinook demo).",
    )
    p.add_argument("--schema", default=None, help="Postgres schema / MySQL database to explore.")
    p.add_argument(
        "--max-rows",
        type=_positive_int,
        default=DEFAULT_MAX_ROWS,
        help=f"Most rows a query may return (default: {DEFAULT_MAX_ROWS}).",
    )
    p.add_argument(
        "--timeout",
        type=_positive_seconds,
        default=DEFAULT_TIMEOUT_S,
        metavar="SECONDS",
        help=f"Stop a query that runs longer than this (default: {DEFAULT_TIMEOUT_S:g}).",
    )
    args = p.parse_args(argv)

    db = open_or_exit(args.db, timeout_s=args.timeout, schema=args.schema)
    # MCP messages are UTF-8 whatever the terminal's locale says.
    for stream in (sys.stdin, sys.stdout):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    print(f"t2s mcp: serving {db.label} on stdio", file=sys.stderr)
    try:
        serve(McpServer(db, max_rows=args.max_rows), sys.stdin, sys.stdout)
    except KeyboardInterrupt:
        pass
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
