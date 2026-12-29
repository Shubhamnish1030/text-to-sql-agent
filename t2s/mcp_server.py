"""A Model Context Protocol (MCP) server for the read-only database tools.

MCP messages are JSON-RPC 2.0. This module is written with the standard library
only, in the same spirit as the hand-written agent loop: every step is visible.
"""

from __future__ import annotations

import json
from typing import Any

# JSON-RPC 2.0 error codes
PARSE_ERROR = -32700       # the text is not JSON
INVALID_REQUEST = -32600   # JSON, but not a JSON-RPC message
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603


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
        if not isinstance(message["method"], str):
            raise RpcError(INVALID_REQUEST, "Invalid request: 'method' must be a string.", request_id)
        if "params" in message and not isinstance(message["params"], (dict, list)):
            raise RpcError(INVALID_REQUEST, "Invalid request: 'params' must be an object or an array.", request_id)
    elif "result" not in message and "error" not in message:
        raise RpcError(INVALID_REQUEST, "Invalid request: a message needs a 'method'.", request_id)
    return message
