"""Agent-loop tests with a scripted fake client -- no API key or network needed."""

import builtins
import json
from types import SimpleNamespace as NS

import anthropic
import pytest

import t2s.__main__ as cli
from conftest import DB_PATH
from t2s.__main__ import main
from t2s.agent import TextToSQLAgent


def tool_use(id, name, **inp):
    return NS(type="tool_use", id=id, name=name, input=inp)


def text(t):
    return NS(type="text", text=t)


def reply(*content, stop="tool_use"):
    return NS(stop_reason=stop, content=list(content), usage=NS(input_tokens=100, output_tokens=20))


class FakeClient:
    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []
        self.beta = NS(messages=NS(create=self._create))

    def _create(self, **kw):
        self.requests.append({**kw, "messages": list(kw["messages"])})
        return self.replies.pop(0)


def test_explore_fix_and_answer(db):
    client = FakeClient([
        reply(tool_use("t1", "list_tables"), tool_use("t2", "describe_table", table="Genre")),
        reply(tool_use("t3", "run_query", sql="SELECT Nme FROM Genre")),  # typo -> error
        reply(tool_use("t4", "final_answer", sql="SELECT COUNT(*) FROM Genre", answer="There are 25 genres.")),
    ])
    agent = TextToSQLAgent(db, client=client)
    steps = []
    res = agent.ask("How many genres?", on_step=steps.append)

    assert res.ok and res.answer == "There are 25 genres."
    assert res.result.rows == [(25,)]
    assert [s.tool for s in steps] == ["list_tables", "describe_table", "run_query", "final_answer"]
    assert steps[2].is_error and "no such column" in steps[2].output
    assert res.turns == 3 and res.input_tokens == 300

    # Both tool results from turn 1 went back in ONE user message, matched by id.
    second = client.requests[1]["messages"]
    results = second[-1]["content"]
    assert [r["tool_use_id"] for r in results] == ["t1", "t2"]
    # The error was fed back to the model with is_error set.
    third = client.requests[2]["messages"][-1]["content"][0]
    assert third["is_error"] is True


def test_blocks_writes_and_lets_model_recover(db):
    client = FakeClient([
        reply(tool_use("t1", "run_query", sql="DELETE FROM Genre")),
        reply(tool_use("t2", "final_answer", sql="SELECT 1", answer="ok")),
    ])
    res = TextToSQLAgent(db, client=client).ask("delete everything")
    assert res.steps[0].is_error and "Only SELECT" in res.steps[0].output
    assert res.ok
    assert db.run_query("SELECT COUNT(*) FROM Genre").rows == [(25,)]


def test_invalid_final_answer_is_retried(db):
    client = FakeClient([
        reply(tool_use("t1", "final_answer", sql="SELECT * FROM Nope", answer="x")),
        reply(tool_use("t2", "final_answer", sql="SELECT COUNT(*) FROM Artist", answer="275 artists")),
    ])
    res = TextToSQLAgent(db, client=client).ask("How many artists?")
    assert res.ok and res.sql == "SELECT COUNT(*) FROM Artist" and res.turns == 2


def test_final_answer_without_an_answer_is_retried(db):
    # the SQL is fine but the answer text is missing: the model is told, the loop goes on
    client = FakeClient([
        reply(tool_use("t1", "final_answer", sql="SELECT COUNT(*) FROM Artist")),
        reply(tool_use("t2", "final_answer", sql="SELECT COUNT(*) FROM Artist", answer="275 artists")),
    ])
    res = TextToSQLAgent(db, client=client).ask("How many artists?")
    assert res.ok and res.answer == "275 artists" and res.turns == 2
    assert res.steps[0].is_error and "missing a required argument: answer" in res.steps[0].output


def test_plain_text_end_falls_back_to_last_query(db):
    client = FakeClient([
        reply(tool_use("t1", "run_query", sql="SELECT COUNT(*) FROM Customer")),
        reply(text("There are 59 customers."), stop="end_turn"),
    ])
    res = TextToSQLAgent(db, client=client).ask("How many customers?")
    assert res.answer == "There are 59 customers."
    assert res.sql == "SELECT COUNT(*) FROM Customer"


def test_stopping_with_no_text_and_no_query_is_not_ok(db):
    res = TextToSQLAgent(db, client=FakeClient([reply(stop="end_turn")])).ask("x")
    assert res.answer == "No answer produced." and not res.ok
    assert res.sql is None and res.result is None and res.turns == 1


def test_text_cut_off_by_the_token_limit_is_not_ok(db):
    # the text is kept, but an answer that was cut short is not reported as a success
    client = FakeClient([reply(text("The top genre is"), stop="max_tokens")])
    res = TextToSQLAgent(db, client=client).ask("top genre?")
    assert res.answer == "The top genre is" and not res.ok


def test_turn_limit_keeps_the_last_query_that_worked(db):
    client = FakeClient([
        reply(tool_use("t1", "run_query", sql="SELECT COUNT(*) FROM Genre")),
        reply(tool_use("t2", "run_query", sql="SELECT COUNT(*) FROM Nope")),  # fails, so it is not kept
    ])
    res = TextToSQLAgent(db, client=client, max_turns=2).ask("How many genres?")
    assert not res.ok and res.answer == "Stopped after 2 turns without a final answer."
    assert res.sql == "SELECT COUNT(*) FROM Genre" and res.result.rows == [(25,)]
    assert [step.is_error for step in res.steps] == [False, True]


def test_calls_after_final_answer_in_the_same_turn_still_run(db):
    # every tool call of a turn is run and recorded, then the loop ends without another model call
    client = FakeClient([
        reply(
            tool_use("t1", "final_answer", sql="SELECT COUNT(*) FROM Genre", answer="25 genres"),
            tool_use("t2", "list_tables"),
        ),
    ])
    res = TextToSQLAgent(db, client=client).ask("How many genres?")
    assert res.ok and res.answer == "25 genres" and res.turns == 1
    assert [step.tool for step in res.steps] == ["final_answer", "list_tables"]
    assert res.result.rows == [(25,)]


def test_refusal_and_turn_limit(db):
    res = TextToSQLAgent(db, client=FakeClient([reply(stop="refusal")])).ask("x")
    assert not res.ok and "declined" in res.answer

    loop = [reply(tool_use(f"t{i}", "list_tables")) for i in range(3)]
    res = TextToSQLAgent(db, client=FakeClient(loop), max_turns=3).ask("x")
    assert not res.ok and "3 turns" in res.answer


def test_request_shape(db):
    client = FakeClient([reply(tool_use("t1", "final_answer", sql="SELECT 1", answer="1"))])
    TextToSQLAgent(db, client=client).ask("q")
    req = client.requests[0]
    assert req["model"] == "claude-opus-5-5"
    assert req["thinking"] == {"type": "adaptive"}
    assert req["fallbacks"] == "default"
    assert all(t["strict"] and t["input_schema"]["additionalProperties"] is False for t in req["tools"])


def test_max_rows_caps_query_results(db):
    client = FakeClient([
        reply(tool_use("t1", "run_query", sql="SELECT TrackId FROM Track")),
        reply(tool_use("t2", "final_answer", sql="SELECT TrackId FROM Track", answer="many")),
    ])
    res = TextToSQLAgent(db, client=client, max_rows=5).ask("list the tracks")
    assert len(res.result.rows) == 5 and res.result.truncated
    # The model was told the result was cut off, not that the table has 5 rows.
    first_result = client.requests[1]["messages"][-1]["content"][0]["content"]
    assert "5+" in first_result


def test_default_row_cap_is_unchanged(db):
    client = FakeClient([reply(tool_use("t1", "final_answer", sql="SELECT TrackId FROM Track", answer="many"))])
    res = TextToSQLAgent(db, client=client).ask("list the tracks")
    assert len(res.result.rows) == 200 and res.result.truncated


@pytest.mark.parametrize("value", ["0", "-3", "abc"])
def test_cli_rejects_a_bad_max_rows(value, capsys):
    with pytest.raises(SystemExit) as exit_info:
        main(["--max-rows", value, "a question"])
    assert exit_info.value.code == 2
    assert "--max-rows" in capsys.readouterr().err


def _run_cli_with(monkeypatch, replies, *argv):
    client = FakeClient(replies)
    monkeypatch.setattr(cli, "TextToSQLAgent", lambda db, **kw: TextToSQLAgent(db, client=client, **kw))
    return main(["--db", str(DB_PATH), *argv])


def test_cli_json_prints_answer_sql_and_rows(db, monkeypatch, capsys):
    sql = "SELECT Name, GenreId FROM Genre ORDER BY GenreId LIMIT 2"
    replies = [
        reply(tool_use("t1", "list_tables")),
        reply(tool_use("t2", "final_answer", sql=sql, answer="Rock and Jazz.")),
    ]
    assert _run_cli_with(monkeypatch, replies, "--json", "first", "two", "genres") == 0

    captured = capsys.readouterr()
    assert json.loads(captured.out) == {
        "question": "first two genres",
        "ok": True,
        "answer": "Rock and Jazz.",
        "sql": sql,
        "columns": ["Name", "GenreId"],
        "rows": [["Rock", 1], ["Jazz", 2]],
        "truncated": False,
        "model_calls": 2,
        "tool_calls": 2,
        "input_tokens": 200,
        "output_tokens": 40,
    }
    # the tool-call log stays on stderr, so stdout is JSON and nothing else
    assert "list_tables" in captured.err


def test_cli_json_without_a_query_result(db, monkeypatch, capsys):
    assert _run_cli_with(monkeypatch, [reply(stop="refusal")], "--json", "--quiet", "x") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False and out["sql"] is None and out["rows"] is None


def test_cli_without_json_prints_the_plain_table(db, monkeypatch, capsys):
    replies = [reply(tool_use("t1", "final_answer", sql="SELECT COUNT(*) AS n FROM Genre", answer="25 genres."))]
    assert _run_cli_with(monkeypatch, replies, "how many genres") == 0
    out = capsys.readouterr().out
    assert "25 genres." in out and "SQL:" in out and "(1 rows)" in out


def test_cli_missing_database_file_exits_with_a_message(tmp_path):
    missing = tmp_path / "nope.db"
    with pytest.raises(SystemExit) as exit_info:
        main(["--db", str(missing), "a question"])
    message = str(exit_info.value.code)
    assert message == f"Database not found: {missing.resolve()}."


def test_cli_missing_sample_database_says_how_to_get_it(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "DEFAULT_DB", tmp_path / "chinook.db")
    monkeypatch.delenv("T2S_DB", raising=False)
    with pytest.raises(SystemExit) as exit_info:
        main(["a question"])
    assert "scripts/download_chinook.py" in str(exit_info.value.code)


@pytest.mark.parametrize("url, expected", [
    ("oracle://u:p@localhost/shop", "Cannot open the database: Unsupported database 'oracle'. Use postgresql or mysql."),
    ("://nothing", "Cannot open the database: Could not parse SQLAlchemy URL from given URL string"),
])
def test_cli_bad_database_url_exits_with_a_message(url, expected):
    with pytest.raises(SystemExit) as exit_info:
        main(["--db", url, "a question"])
    assert str(exit_info.value.code) == expected


def test_cli_missing_database_driver_says_which_urls_work(monkeypatch):
    def no_driver(target, **kw):
        raise ModuleNotFoundError("No module named 'MySQLdb'")

    monkeypatch.setattr(cli, "open_database", no_driver)
    with pytest.raises(SystemExit) as exit_info:
        main(["--db", "mysql://u:p@localhost/shop", "a question"])
    message = str(exit_info.value.code)
    assert "No module named 'MySQLdb'" in message and "mysql+pymysql://" in message


class DownClient:
    """A client whose every call fails the way a lost network connection does."""

    def __init__(self):
        self.beta = NS(messages=NS(create=self._create))

    def _create(self, **kw):
        # request=None: the error only stores the request, and the CLI never reads it
        raise anthropic.APIConnectionError(request=None)


def test_cli_exits_with_1_when_the_api_call_fails(db, monkeypatch, capsys):
    monkeypatch.setattr(cli, "TextToSQLAgent", lambda db, **kw: TextToSQLAgent(db, client=DownClient(), **kw))
    assert main(["--db", str(DB_PATH), "how many genres"]) == 1
    captured = capsys.readouterr()
    assert "API error: Connection error." in captured.err
    assert captured.out == ""


def test_cli_interactive_mode_keeps_going_after_an_api_error(db, monkeypatch, capsys):
    monkeypatch.setattr(cli, "TextToSQLAgent", lambda db, **kw: TextToSQLAgent(db, client=DownClient(), **kw))
    typed = iter(["first question", "second question"])

    def fake_input(prompt):
        try:
            return next(typed)
        except StopIteration:
            raise EOFError  # what Ctrl-D does

    monkeypatch.setattr(builtins, "input", fake_input)
    assert main(["--db", str(DB_PATH)]) == 0
    assert capsys.readouterr().err.count("API error") == 2


def test_cli_tables_lists_the_tables_without_calling_the_model(db, monkeypatch, capsys):
    def must_not_run(*args, **kw):
        raise AssertionError("the agent was created")

    monkeypatch.setattr(cli, "TextToSQLAgent", must_not_run)
    assert main(["--db", str(DB_PATH), "--tables"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "Album", "Artist", "Customer", "Employee", "Genre", "Invoice",
        "InvoiceLine", "MediaType", "Playlist", "PlaylistTrack", "Track",
    ]


def test_cli_describe_shows_one_table_without_calling_the_model(db, monkeypatch, capsys):
    def must_not_run(*args, **kw):
        raise AssertionError("the agent was created")

    monkeypatch.setattr(cli, "TextToSQLAgent", must_not_run)
    assert main(["--db", str(DB_PATH), "--describe", "genre"]) == 0  # the name is case-insensitive
    assert capsys.readouterr().out.splitlines() == [
        "Table Genre (25 rows)",
        "Columns:",
        "  - GenreId INTEGER PRIMARY KEY NOT NULL",
        "  - Name NVARCHAR(120)",
    ]


def test_cli_describe_an_unknown_table_lists_the_real_ones(db):
    with pytest.raises(SystemExit) as exit_info:
        main(["--db", str(DB_PATH), "--describe", "Songs"])
    message = str(exit_info.value.code)
    assert message.startswith("Unknown table 'Songs'. Available: Album, Artist,")


SLOW_SQL = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) SELECT COUNT(*) FROM c"


def test_cli_timeout_stops_a_slow_query(db, monkeypatch, capsys):
    replies = [
        reply(tool_use("t1", "run_query", sql=SLOW_SQL)),  # never finishes on its own
        reply(tool_use("t2", "final_answer", sql="SELECT 1 AS one", answer="gave up")),
    ]
    assert _run_cli_with(monkeypatch, replies, "--timeout", "0.2", "count forever") == 0
    captured = capsys.readouterr()
    assert "Error: Query exceeded 0.2s timeout." in captured.err
    assert "gave up" in captured.out


@pytest.mark.parametrize("value", ["0", "-1", "soon", "nan", "inf"])
def test_cli_rejects_a_bad_timeout(value, capsys):
    with pytest.raises(SystemExit) as exit_info:
        main(["--timeout", value, "a question"])
    assert exit_info.value.code == 2
    assert "--timeout" in capsys.readouterr().err


def test_cli_max_turns_limits_the_model_calls(db, monkeypatch, capsys):
    # the model keeps exploring and never answers
    replies = [reply(tool_use(f"t{i}", "list_tables")) for i in range(5)]
    assert _run_cli_with(monkeypatch, replies, "--max-turns", "2", "--json", "--quiet", "x") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["model_calls"] == 2 and out["ok"] is False
    assert out["answer"] == "Stopped after 2 turns without a final answer."


@pytest.mark.parametrize("value", ["0", "-2", "many"])
def test_cli_rejects_a_bad_max_turns(value, capsys):
    with pytest.raises(SystemExit) as exit_info:
        main(["--max-turns", value, "a question"])
    assert exit_info.value.code == 2
    assert "--max-turns" in capsys.readouterr().err


def _first_message(client):
    return client.requests[0]["messages"][0]["content"]


def test_hint_tables_adds_the_suggested_tables_to_the_question(db):
    answer = reply(tool_use("t1", "final_answer", sql="SELECT 1", answer="ok"))
    client = FakeClient([answer])
    res = TextToSQLAgent(db, client=client, hint_tables=True).ask("playlists and artists")

    assert _first_message(client) == (
        "playlists and artists\n\n"
        "Hint from matching the question's words to the schema (a guess, it can be wrong or incomplete): "
        "start with Artist, Playlist, PlaylistTrack, Album; Track may be needed to join them."
    )
    assert res.question == "playlists and artists"  # the result keeps the question as it was asked


def test_no_hint_is_sent_by_default_or_when_nothing_matches(db):
    answer = reply(tool_use("t1", "final_answer", sql="SELECT 1", answer="ok"))
    client = FakeClient([answer])
    TextToSQLAgent(db, client=client).ask("playlists and artists")
    assert _first_message(client) == "playlists and artists"

    client = FakeClient([answer])
    TextToSQLAgent(db, client=client, hint_tables=True).ask("How many songs are there?")
    assert _first_message(client) == "How many songs are there?"


def test_cli_hint_tables_turns_the_hint_on(db, monkeypatch, capsys):
    client = FakeClient([reply(tool_use("t1", "final_answer", sql="SELECT 1", answer="ok"))])
    monkeypatch.setattr(cli, "TextToSQLAgent", lambda db, **kw: TextToSQLAgent(db, client=client, **kw))
    assert main(["--db", str(DB_PATH), "--hint-tables", "How many genres are there?"]) == 0
    assert _first_message(client).endswith("start with Genre, Track.")


def test_cli_csv_saves_the_rows_of_the_agents_answer(db, monkeypatch, tmp_path, capsys):
    out = tmp_path / "answer.csv"
    sql = "SELECT Name, GenreId FROM Genre ORDER BY GenreId LIMIT 2"
    replies = [reply(tool_use("t1", "final_answer", sql=sql, answer="Rock and Jazz."))]
    assert _run_cli_with(monkeypatch, replies, "--csv", str(out), "first two genres") == 0
    assert out.read_text(encoding="utf-8").splitlines() == ["Name,GenreId", "Rock,1", "Jazz,2"]
    assert f"Wrote 2 rows to {out}" in capsys.readouterr().err


def test_cli_csv_writes_nothing_when_the_agent_has_no_result(db, monkeypatch, tmp_path):
    out = tmp_path / "answer.csv"
    replies = [reply(text("I cannot answer that."), stop="end_turn")]
    assert _run_cli_with(monkeypatch, replies, "--csv", str(out), "what is love") == 0
    assert not out.exists()


def test_cli_history_adds_each_question_to_the_file(db, monkeypatch, tmp_path):
    log = tmp_path / "history.jsonl"
    for question in ("how many genres", "and again"):
        replies = [reply(tool_use("t1", "final_answer", sql="SELECT COUNT(*) FROM Genre", answer="25."))]
        assert _run_cli_with(monkeypatch, replies, "--quiet", "--history", str(log), question) == 0

    entries = [json.loads(line) for line in log.read_text().splitlines()]
    assert [e["question"] for e in entries] == ["how many genres", "and again"]
    assert entries[0]["database"] == "chinook.db" and entries[0]["sql"] == "SELECT COUNT(*) FROM Genre"
    assert entries[0]["rows"] == 1 and entries[0]["model_calls"] == 1


def test_cli_history_file_can_come_from_the_environment(db, monkeypatch, tmp_path):
    log = tmp_path / "from_env.jsonl"
    monkeypatch.setenv("T2S_HISTORY", str(log))
    replies = [reply(tool_use("t1", "final_answer", sql="SELECT 1", answer="1."))]
    assert _run_cli_with(monkeypatch, replies, "--quiet", "one") == 0
    assert json.loads(log.read_text())["question"] == "one"


def _count_real_queries(monkeypatch):
    """Count how often SQL really reaches SQLite."""
    from t2s.db import Database

    ran = []
    real = Database.run_query

    def counting(self, sql, max_rows=200):
        ran.append(sql)
        return real(self, sql, max_rows=max_rows)

    monkeypatch.setattr(Database, "run_query", counting)
    return ran


def _test_then_submit(sql):
    return [
        reply(tool_use("t1", "run_query", sql=sql)),
        reply(tool_use("t2", "final_answer", sql=sql, answer="25 genres.")),
    ]


def test_cli_cache_runs_a_tested_and_then_submitted_query_once(db, monkeypatch, capsys):
    sql = "SELECT COUNT(*) FROM Genre"
    ran = _count_real_queries(monkeypatch)
    assert _run_cli_with(monkeypatch, _test_then_submit(sql), "--cache", "how many genres") == 0
    assert ran == [sql]
    assert "25 genres." in capsys.readouterr().out


def test_cli_without_cache_runs_it_twice(db, monkeypatch):
    sql = "SELECT COUNT(*) FROM Genre"
    ran = _count_real_queries(monkeypatch)
    assert _run_cli_with(monkeypatch, _test_then_submit(sql), "how many genres") == 0
    assert ran == [sql, sql]
