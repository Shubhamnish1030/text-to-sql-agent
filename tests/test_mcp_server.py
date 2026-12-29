"""MCP server tests -- no network, no API key and no MCP client library needed."""

import io
import json
import subprocess
import sys

import pytest

from conftest import DB_PATH, ROOT

from t2s.mcp_server import (
    INTERNAL_ERROR,
    INVALID_PARAMS,
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    PARSE_ERROR,
    PROTOCOL_VERSIONS,
    McpServer,
    RpcError,
    argument_problem,
    error_response,
    main,
    mcp_tools,
    parse_message,
    result_response,
    serve,
)
from t2s.tools import TOOLS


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
    ('{"jsonrpc": "2.0", "id": null, "method": "ping"}', "'id' must not be null", None),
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


def send(server, method, params=None, request_id=1):
    """Send one request through handle_line, the way a client would, and decode the reply."""
    message = {"jsonrpc": "2.0", "id": request_id, "method": method}
    if params is not None:
        message["params"] = params
    return json.loads(server.handle_line(json.dumps(message)))


@pytest.fixture
def server(db):
    return McpServer(db)


def test_ping_is_answered_with_an_empty_result(server):
    assert send(server, "ping", request_id="abc") == {"jsonrpc": "2.0", "id": "abc", "result": {}}


def test_an_unknown_method_is_an_error_with_the_same_id(server):
    reply = send(server, "resources/list", request_id=9)
    assert reply["id"] == 9 and "result" not in reply
    assert reply["error"] == {"code": METHOD_NOT_FOUND, "message": "Method not found: resources/list"}


def test_notifications_and_responses_get_no_reply(server):
    assert server.handle_line('{"jsonrpc": "2.0", "method": "notifications/initialized"}') is None
    assert server.handle_line('{"jsonrpc": "2.0", "method": "notifications/made_up"}') is None
    assert server.handle_line('{"jsonrpc": "2.0", "id": 1, "result": {}}') is None


def test_bad_input_gets_an_error_reply_instead_of_an_exception(server):
    reply = json.loads(server.handle_line("{not json"))
    assert reply["id"] is None and reply["error"]["code"] == PARSE_ERROR
    reply = json.loads(server.handle_line('{"jsonrpc": "2.0", "id": 5, "method": 7}'))
    assert reply["id"] == 5 and reply["error"]["code"] == INVALID_REQUEST


def test_params_given_as_a_list_are_refused(server):
    reply = send(server, "ping", params=[1, 2])
    assert reply["error"] == {"code": INVALID_PARAMS, "message": "Invalid params: 'params' must be an object."}


def test_a_reply_is_always_a_single_line(server):
    # stdio messages are separated by newlines, so a reply must not contain one
    line = server.handle_line(json.dumps({"jsonrpc": "2.0", "id": "a\nb", "method": "no\nsuch"}))
    assert "\n" not in line and json.loads(line)["id"] == "a\nb"


def initialize(server, version="2025-06-18"):
    params = {"protocolVersion": version, "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}}
    return send(server, "initialize", params)


def test_initialize_describes_the_server(server):
    result = initialize(server)["result"]
    assert result["protocolVersion"] == "2025-06-18"
    assert result["capabilities"] == {"tools": {}}  # tools only: no resources, prompts or logging
    assert result["serverInfo"] == {"name": "t2s", "version": "0.1.0"}
    assert "SQLite database chinook.db" in result["instructions"]


@pytest.mark.parametrize("version", PROTOCOL_VERSIONS)
def test_initialize_accepts_every_version_it_knows(server, version):
    assert initialize(server, version)["result"]["protocolVersion"] == version


@pytest.mark.parametrize("version", ["2099-01-01", "1.0", ""])
def test_initialize_offers_its_newest_version_when_the_clients_is_unknown(server, version):
    assert initialize(server, version)["result"]["protocolVersion"] == PROTOCOL_VERSIONS[0]


def test_initialize_without_a_protocol_version_is_refused(server):
    reply = send(server, "initialize", {"capabilities": {}})
    assert reply["error"]["code"] == INVALID_PARAMS and "protocolVersion" in reply["error"]["message"]
    assert send(server, "initialize")["error"]["code"] == INVALID_PARAMS  # no params at all


def test_tools_list_offers_the_database_tools(server):
    tools = send(server, "tools/list")["result"]["tools"]
    assert [t["name"] for t in tools] == [
        "list_tables", "find_tables", "describe_table", "sample_rows", "run_query", "explain_query",
    ]
    for tool in tools:
        # no Claude-API-only keys like "strict"
        assert set(tool) <= {"name", "description", "inputSchema", "outputSchema", "annotations"}
        assert tool["inputSchema"]["type"] == "object"
    assert send(server, "tools/list", {"cursor": "ignored"})["result"] == {"tools": tools}


def test_final_answer_is_not_offered_over_mcp():
    # it belongs to the agent loop; an MCP client's own model writes the answer
    assert "final_answer" in [t["name"] for t in TOOLS]
    assert "final_answer" not in [t["name"] for t in mcp_tools()]


def test_mcp_tools_reuse_the_agents_definitions():
    by_name = {t["name"]: t for t in TOOLS}
    for tool in mcp_tools():
        if tool["name"] in ("find_tables", "explain_query"):
            continue  # these two only exist over MCP
        assert tool["description"] == by_name[tool["name"]]["description"]
        if tool["name"] != "sample_rows":
            assert tool["inputSchema"] == by_name[tool["name"]]["input_schema"]


def test_limit_of_sample_rows_is_optional_over_mcp(server):
    schema = next(t for t in mcp_tools() if t["name"] == "sample_rows")["inputSchema"]
    assert schema["required"] == ["table"]
    assert schema["properties"]["limit"]["description"] == "Rows to return, 1-10. Default 3."
    # the agent's own schema is strict, so there every argument stays required
    agent_schema = next(t for t in TOOLS if t["name"] == "sample_rows")["input_schema"]
    assert agent_schema["required"] == ["table", "limit"]
    assert agent_schema["properties"]["limit"]["description"] == "Rows to return, 1-10."

    lines = text_of(call(server, "sample_rows", {"table": "Genre"})).splitlines()
    assert lines[-1] == "(3 rows)"
    lines = text_of(call(server, "sample_rows", {"table": "Genre", "limit": 1})).splitlines()
    assert lines[-1] == "(1 rows)"


def call(server, name, arguments=None):
    """Call one tool and return the result part of the reply."""
    params = {"name": name}
    if arguments is not None:
        params["arguments"] = arguments
    return send(server, "tools/call", params)["result"]


def text_of(result):
    assert [block["type"] for block in result["content"]] == ["text"]
    return result["content"][0]["text"]


def test_list_tables_can_be_called_with_or_without_arguments(server, db):
    for arguments in (None, {}):
        result = call(server, "list_tables", arguments)
        assert result["isError"] is False
        assert text_of(result).splitlines() == db.list_tables()


def test_describe_table_returns_the_same_text_the_agent_sees(server, db):
    result = call(server, "describe_table", {"table": "album"})  # the name is case-insensitive
    assert result["isError"] is False
    assert text_of(result) == db.describe_table("Album")
    assert "ArtistId -> Artist.ArtistId" in text_of(result)


def test_sample_rows_returns_a_small_table(server):
    lines = text_of(call(server, "sample_rows", {"table": "Genre", "limit": 2})).splitlines()
    assert lines == ["GenreId | Name", "1 | Rock", "2 | Jazz", "(2 rows)"]


def test_a_failing_tool_is_a_result_with_is_error_set(server):
    result = call(server, "describe_table", {"table": "Songs"})
    assert result["isError"] is True
    # the message names the real tables, so the client's model can correct itself
    assert text_of(result).startswith("Error: Unknown table 'Songs'. Available: Album, Artist")
    result = call(server, "describe_table", {})
    assert result["isError"] is True and "missing a required argument: table" in text_of(result)


@pytest.mark.parametrize("name", ["final_answer", "drop_table", ""])
def test_calling_a_tool_that_is_not_offered_is_a_protocol_error(server, name):
    reply = send(server, "tools/call", {"name": name, "arguments": {"sql": "SELECT 1", "answer": "1"}})
    assert reply["error"] == {"code": INVALID_PARAMS, "message": f"Unknown tool: {name}"}


@pytest.mark.parametrize("params, problem", [
    ({}, "'name' must be a string"),
    ({"name": 5}, "'name' must be a string"),
    ({"name": "list_tables", "arguments": []}, "'arguments' must be an object"),
    ({"name": "list_tables", "arguments": "none"}, "'arguments' must be an object"),
])
def test_a_malformed_tool_call_is_a_protocol_error(server, params, problem):
    reply = send(server, "tools/call", params)
    assert reply["error"]["code"] == INVALID_PARAMS and problem in reply["error"]["message"]


@pytest.mark.parametrize("name, arguments, problem", [
    ("describe_table", {"table": 5}, "Argument 'table' of tool 'describe_table' must be a string, got 5"),
    ("describe_table", {"table": None}, "Argument 'table' of tool 'describe_table' must be a string, got null"),
    ("describe_table", {"table": ["Album"]}, "must be a string, got [\"Album\"]"),
    ("sample_rows", {"table": "Genre", "limit": "2"}, "Argument 'limit' of tool 'sample_rows' must be a whole number, got \"2\""),
    ("sample_rows", {"table": "Genre", "limit": 2.5}, "must be a whole number, got 2.5"),
    ("sample_rows", {"table": "Genre", "limit": True}, "must be a whole number, got true"),
    ("run_query", {"sql": {"text": "SELECT 1"}}, "Argument 'sql' of tool 'run_query' must be a string"),
    ("run_query", {"query": "SELECT 1"}, "Tool 'run_query' has no argument named: query"),
    ("list_tables", {"schema": "public", "all": True}, "Tool 'list_tables' has no argument named: schema, all"),
])
def test_arguments_of_the_wrong_type_or_name_are_tool_errors(server, name, arguments, problem):
    result = call(server, name, arguments)
    assert result["isError"] is True
    assert problem in text_of(result) and text_of(result).startswith("Error: ")


def test_arguments_that_fit_the_schema_have_no_problem():
    assert argument_problem("sample_rows", {"table": "Genre", "limit": 3}) is None
    assert argument_problem("list_tables", {}) is None
    # a missing argument is reported by the tool itself, with the same words the agent gets
    assert argument_problem("run_query", {}) is None


def test_run_query_returns_the_rows_as_text_and_as_data(server):
    result = call(server, "run_query", {"sql": "SELECT GenreId, Name FROM Genre ORDER BY GenreId LIMIT 2"})
    assert result["isError"] is False
    assert text_of(result).splitlines() == ["GenreId | Name", "1 | Rock", "2 | Jazz", "(2 rows)"]
    assert result["structuredContent"] == {
        "columns": ["GenreId", "Name"],
        "rows": [[1, "Rock"], [2, "Jazz"]],
        "truncated": False,
    }


@pytest.mark.parametrize("sql, message", [
    ("DELETE FROM Genre", "Only SELECT (or WITH ... SELECT) queries are allowed."),
    ("SELECT 1; DROP TABLE Genre", "Only one statement is allowed per query."),
    ("SELECT '--'; DELETE FROM Track", "Only one statement is allowed per query."),
    ("WITH x AS (SELECT 1) INSERT INTO Genre SELECT 99, 'x'", "Keyword 'INSERT' is not allowed."),
])
def test_writes_are_refused_over_mcp_and_nothing_changes(server, db, sql, message):
    result = call(server, "run_query", {"sql": sql})
    assert result["isError"] is True and text_of(result) == f"Error: {message}"
    assert "structuredContent" not in result
    assert db.run_query("SELECT COUNT(*) FROM Genre").rows == [(25,)]


def test_a_sql_mistake_is_a_tool_error_the_client_can_fix(server):
    result = call(server, "run_query", {"sql": "SELECT Title FROM Albums"})
    assert result["isError"] is True and "no such table: Albums" in text_of(result)


def test_the_row_cap_applies_to_the_text_and_the_data(db):
    result = call(McpServer(db, max_rows=5), "run_query", {"sql": "SELECT TrackId FROM Track ORDER BY TrackId"})
    assert text_of(result).splitlines()[-1] == "(5+ rows, showing first 5)"
    assert result["structuredContent"]["rows"] == [[1], [2], [3], [4], [5]]
    assert result["structuredContent"]["truncated"] is True


def test_the_data_has_rows_the_text_leaves_out(server):
    result = call(server, "run_query", {"sql": "SELECT TrackId FROM Track ORDER BY TrackId LIMIT 120"})
    assert text_of(result).splitlines()[-1] == "(120 rows, showing first 50)"
    assert len(result["structuredContent"]["rows"]) == 120


def test_only_the_tools_that_return_rows_declare_an_output_schema(server):
    tools = {t["name"]: t for t in send(server, "tools/list")["result"]["tools"]}
    assert "outputSchema" in tools["run_query"] and "outputSchema" in tools["sample_rows"]
    assert "outputSchema" not in tools["list_tables"] and "outputSchema" not in tools["describe_table"]
    assert "structuredContent" not in call(server, "list_tables")
    sample = call(server, "sample_rows", {"table": "Genre", "limit": 1})["structuredContent"]
    assert sample == {"columns": ["GenreId", "Name"], "rows": [[1, "Rock"]], "truncated": False}


def test_values_json_has_no_type_for_are_sent_as_text(server):
    # a BLOB comes back from SQLite as bytes, which json.dumps cannot write on its own
    reply = server.handle_line(json.dumps({
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "run_query", "arguments": {"sql": "SELECT x'4142' AS blob"}},
    }))
    assert json.loads(reply)["result"]["structuredContent"]["rows"] == [["b'AB'"]]


def test_serve_answers_each_line_until_the_input_ends(server):
    lines = [
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),  # no reply to this one
        "",                                                                    # nor to a blank line
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "list_tables"}}),
        "{broken",
        json.dumps({"jsonrpc": "2.0", "id": 3, "method": "ping"}),
    ]
    stdout = io.StringIO()
    serve(server, io.StringIO("\n".join(lines) + "\n"), stdout)

    replies = [json.loads(line) for line in stdout.getvalue().splitlines()]
    assert [r["id"] for r in replies] == [1, 2, None, 3]
    assert replies[0]["result"]["serverInfo"]["name"] == "t2s"
    assert "Album" in replies[1]["result"]["content"][0]["text"]
    assert replies[2]["error"]["code"] == PARSE_ERROR  # a broken line does not stop the server
    assert replies[3]["result"] == {}
    assert stdout.getvalue().endswith("\n")


def test_serve_flushes_every_reply(server):
    class CountingOut(io.StringIO):
        flushes = 0

        def flush(self):
            self.flushes += 1
            super().flush()

    stdout = CountingOut()
    ping = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"})
    serve(server, io.StringIO(f"{ping}\n{ping}\n"), stdout)
    assert stdout.flushes == 2


def test_serve_accepts_a_last_line_without_a_newline_and_windows_line_ends(server):
    stdout = io.StringIO()
    ping = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"})
    serve(server, io.StringIO(f"{ping}\r\n{ping}"), stdout)
    assert len(stdout.getvalue().splitlines()) == 2


def test_an_unexpected_failure_is_an_internal_error_and_the_server_goes_on(server, capsys):
    def broken(params):
        raise RuntimeError("connection lost")

    server._methods["tools/list"] = broken
    reply = send(server, "tools/list", request_id=4)
    assert reply == {
        "jsonrpc": "2.0",
        "id": 4,
        "error": {"code": INTERNAL_ERROR, "message": "Internal error: RuntimeError: connection lost"},
    }
    captured = capsys.readouterr()
    assert captured.err == "t2s mcp: tools/list failed: RuntimeError: connection lost\n"
    assert captured.out == ""  # stdout is for protocol messages only
    assert send(server, "ping")["result"] == {}


def test_main_serves_the_database_given_with_db(db, monkeypatch, capsys):
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
               "params": {"name": "run_query", "arguments": {"sql": "SELECT TrackId FROM Track"}}}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(request) + "\n"))
    assert main(["--db", str(DB_PATH), "--max-rows", "4"]) == 0

    captured = capsys.readouterr()
    reply = json.loads(captured.out)  # exactly one line of JSON on stdout
    assert len(reply["result"]["structuredContent"]["rows"]) == 4
    assert captured.err == "t2s mcp: serving chinook.db on stdio\n"


def test_main_reports_a_missing_database_on_stderr_not_stdout(tmp_path, capsys):
    with pytest.raises(SystemExit) as exit_info:
        main(["--db", str(tmp_path / "nope.db")])
    assert "Database not found" in str(exit_info.value)
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("option, value", [("--max-rows", "0"), ("--timeout", "-1")])
def test_main_rejects_bad_limits(option, value, capsys):
    with pytest.raises(SystemExit) as exit_info:
        main([option, value])
    assert exit_info.value.code == 2 and option in capsys.readouterr().err


def test_the_server_works_as_a_real_subprocess(db):
    """Start `python -m t2s.mcp_server` the way an MCP client does and talk to it over pipes."""
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "run_query", "arguments": {"sql": "SELECT COUNT(*) AS n FROM Artist"}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
         "params": {"name": "run_query", "arguments": {"sql": "DELETE FROM Artist"}}},
    ]
    done = subprocess.run(
        [sys.executable, "-m", "t2s.mcp_server", "--db", str(DB_PATH)],
        input="".join(json.dumps(m) + "\n" for m in messages),
        capture_output=True, text=True, cwd=ROOT, timeout=60,
    )
    assert done.returncode == 0
    replies = [json.loads(line) for line in done.stdout.splitlines()]
    assert [r["id"] for r in replies] == [1, 2, 3, 4]
    assert replies[0]["result"]["protocolVersion"] == "2025-06-18"
    assert len(replies[1]["result"]["tools"]) == 6
    assert replies[2]["result"]["structuredContent"]["rows"] == [[275]]
    assert replies[3]["result"]["isError"] is True
    assert "serving chinook.db" in done.stderr


def test_every_tool_is_marked_read_only(server):
    tools = send(server, "tools/list")["result"]["tools"]
    for tool in tools:
        notes = tool["annotations"]
        assert notes["readOnlyHint"] is True and notes["idempotentHint"] is True
        assert notes["openWorldHint"] is False
        assert notes["title"] and notes["title"] != tool["name"]
    assert len({t["annotations"]["title"] for t in tools}) == len(tools)


def test_find_tables_suggests_tables_and_the_joins_between_them(server):
    result = call(server, "find_tables", {"question": "playlists and artists"})
    assert result["isError"] is False and "structuredContent" not in result
    assert text_of(result).splitlines() == [
        "Tables that match the question: Artist, Playlist, PlaylistTrack, Album",
        "Tables needed to join them: Track",
    ]


def test_find_tables_says_when_nothing_matches_and_points_to_list_tables(server):
    result = call(server, "find_tables", {"question": "How many songs are there?"})
    assert result["isError"] is False
    assert text_of(result) == (
        "No table or column name shares a word with the question. Use list_tables to see what exists."
    )


@pytest.mark.parametrize("arguments, problem", [
    ({}, "Tool 'find_tables' is missing a required argument: question"),
    ({"question": 5}, "Argument 'question' of tool 'find_tables' must be a string, got 5"),
    ({"q": "tracks"}, "Tool 'find_tables' has no argument named: q"),
])
def test_find_tables_checks_its_arguments_like_the_other_tools(server, arguments, problem):
    result = call(server, "find_tables", arguments)
    assert result["isError"] is True and text_of(result) == f"Error: {problem}"


def test_explain_query_returns_the_plan_without_running_the_query(server, db):
    result = call(server, "explain_query", {"sql": "SELECT * FROM Track WHERE TrackId = 5"})
    assert result["isError"] is False and "structuredContent" not in result
    assert text_of(result) == db.explain("SELECT * FROM Track WHERE TrackId = 5")
    assert "PRIMARY KEY" in text_of(result)


@pytest.mark.parametrize("arguments, message", [
    ({"sql": "DELETE FROM Genre"}, "Error: Only SELECT (or WITH ... SELECT) queries are allowed."),
    ({"sql": "SELECT 1; DROP TABLE Genre"}, "Error: Only one statement is allowed per query."),
    ({"sql": "SELECT Title FROM Albums"}, "Error: OperationalError: no such table: Albums"),
    ({}, "Error: Tool 'explain_query' is missing a required argument: sql"),
    ({"sql": 7}, "Error: Argument 'sql' of tool 'explain_query' must be a string, got 7"),
])
def test_explain_query_failures_are_tool_errors(server, db, arguments, message):
    result = call(server, "explain_query", arguments)
    assert result["isError"] is True and text_of(result) == message
    assert db.run_query("SELECT COUNT(*) FROM Genre").rows == [(25,)]
