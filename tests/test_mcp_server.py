"""MCP server tests -- no network, no API key and no MCP client library needed."""

import json

import pytest

from t2s.mcp_server import (
    INVALID_REQUEST,
    PARSE_ERROR,
    RpcError,
    error_response,
    parse_message,
    result_response,
)


def test_a_request_and_a_notification_are_parsed():
    request = parse_message('{"jsonrpc": "2.0", "id": 1, "method": "ping"}')
    assert request == {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    note = parse_message('{"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}')
    assert "id" not in note and note["method"] == "notifications/initialized"


def test_a_response_from_the_client_is_a_valid_message():
    assert parse_message('{"jsonrpc": "2.0", "id": "a", "result": {}}')["result"] == {}
    assert "error" in parse_message('{"jsonrpc": "2.0", "id": "a", "error": {"code": 1, "message": "no"}}')


@pytest.mark.parametrize("line", ["", "{", "not json", '{"jsonrpc": "2.0", "id": 1,}'])
def test_text_that_is_not_json_is_a_parse_error(line):
    with pytest.raises(RpcError) as error:
        parse_message(line)
    assert error.value.code == PARSE_ERROR and error.value.request_id is None


@pytest.mark.parametrize("line, problem, request_id", [
    ("[]", "must be a JSON object", None),
    ('"ping"', "must be a JSON object", None),
    ('{"id": 4, "method": "ping"}', "'jsonrpc' must be \"2.0\"", 4),
    ('{"jsonrpc": "1.0", "id": 4, "method": "ping"}', "'jsonrpc' must be \"2.0\"", 4),
    ('{"jsonrpc": "2.0", "id": 5, "method": 7}', "'method' must be a string", 5),
    ('{"jsonrpc": "2.0", "id": 6}', "needs a 'method'", 6),
    ('{"jsonrpc": "2.0", "id": 7, "method": "ping", "params": "x"}', "'params' must be an object or an array", 7),
    ('{"jsonrpc": "2.0", "id": [1], "method": "ping"}', "'id' must be a string or a number", None),
    ('{"jsonrpc": "2.0", "id": true, "method": "ping"}', "'id' must be a string or a number", None),
])
def test_json_that_is_not_a_json_rpc_message_is_an_invalid_request(line, problem, request_id):
    with pytest.raises(RpcError) as error:
        parse_message(line)
    assert error.value.code == INVALID_REQUEST and problem in error.value.message
    # the id is kept when it could be read, so the error can be sent to the right request
    assert error.value.request_id == request_id


def test_responses_have_the_json_rpc_shape():
    assert result_response(3, {"ok": True}) == {"jsonrpc": "2.0", "id": 3, "result": {"ok": True}}
    assert error_response("x", -32601, "Method not found: nope") == {
        "jsonrpc": "2.0",
        "id": "x",
        "error": {"code": -32601, "message": "Method not found: nope"},
    }
    json.dumps(error_response(None, PARSE_ERROR, "Parse error"))  # null id is allowed for errors
