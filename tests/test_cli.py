"""Tests for the CLI options that never call the model."""

import csv
import json

import pytest

import t2s.__main__ as cli
from conftest import DB_PATH
from t2s.__main__ import main


@pytest.fixture(autouse=True)
def no_agent(monkeypatch):
    """Every test here must work without an API key, so creating the agent is a failure."""

    def must_not_run(*args, **kw):
        raise AssertionError("the agent was created")

    monkeypatch.setattr(cli, "TextToSQLAgent", must_not_run)


def run(*argv):
    return main(["--db", str(DB_PATH), *argv])


def test_suggest_tables_shows_matches_and_the_tables_that_join_them(db, capsys):
    assert run("--suggest-tables", "playlists", "and", "artists") == 0
    assert capsys.readouterr().out.splitlines() == [
        # Album is there for its ArtistId column; Track has neither word but joins the two sides
        "Tables that match the question: Artist, Playlist, PlaylistTrack, Album",
        "Tables needed to join them: Track",
    ]


def test_suggest_tables_leaves_out_the_join_line_when_nothing_is_needed(db, capsys):
    assert run("--suggest-tables", "How many genres are there?") == 0
    assert capsys.readouterr().out.splitlines() == ["Tables that match the question: Genre, Track"]
    assert run("--suggest-tables", "Which employees report to Andrew?") == 0
    assert capsys.readouterr().out.splitlines() == ["Tables that match the question: Employee"]


def test_suggest_tables_says_so_when_nothing_matches(db, capsys):
    assert run("--suggest-tables", "How many songs are there?") == 0
    assert capsys.readouterr().out == "No table or column name shares a word with the question.\n"


def test_suggest_tables_needs_a_question(db, capsys):
    with pytest.raises(SystemExit) as exit_info:
        run("--suggest-tables")
    assert exit_info.value.code == 2
    assert "--suggest-tables needs a question" in capsys.readouterr().err


def test_sql_runs_a_query_and_prints_the_table(db, capsys):
    assert run("--sql", "SELECT GenreId, Name FROM Genre ORDER BY GenreId LIMIT 2") == 0
    assert capsys.readouterr().out.splitlines() == ["GenreId | Name", "1 | Rock", "2 | Jazz", "(2 rows)"]


def test_sql_shows_every_row_up_to_the_row_cap(db, capsys):
    assert run("--sql", "SELECT TrackId FROM Track ORDER BY TrackId LIMIT 60") == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[-2:] == ["60", "(60 rows)"]  # the agent's own display stops at 20
    assert run("--sql", "SELECT TrackId FROM Track ORDER BY TrackId", "--max-rows", "3") == 0
    assert capsys.readouterr().out.splitlines() == ["TrackId", "1", "2", "3", "(3+ rows, showing first 3)"]


def test_sql_with_json_prints_the_rows_as_data(db, capsys):
    sql = "SELECT Name FROM Genre ORDER BY GenreId LIMIT 2"
    assert run("--json", "--sql", sql) == 0
    assert json.loads(capsys.readouterr().out) == {
        "sql": sql,
        "columns": ["Name"],
        "rows": [["Rock"], ["Jazz"]],
        "truncated": False,
    }


@pytest.mark.parametrize("sql, message", [
    ("DELETE FROM Genre", "Only SELECT (or WITH ... SELECT) queries are allowed."),
    ("SELECT 1; DROP TABLE Genre", "Only one statement is allowed per query."),
    ("SELECT Title FROM Albums", "OperationalError: no such table: Albums"),
    ("", "Empty query."),
])
def test_sql_goes_through_the_same_checks_as_the_agents_queries(db, capsys, sql, message):
    with pytest.raises(SystemExit) as exit_info:
        run("--sql", sql)
    assert str(exit_info.value.code) == message
    assert capsys.readouterr().out == ""
    assert db.run_query("SELECT COUNT(*) FROM Genre").rows == [(25,)]


def test_sql_cannot_be_combined_with_a_question(db, capsys):
    with pytest.raises(SystemExit) as exit_info:
        run("--sql", "SELECT 1", "how", "many", "genres")
    assert exit_info.value.code == 2
    assert "cannot be combined with a question" in capsys.readouterr().err


def test_csv_saves_the_rows_of_a_sql_query(db, tmp_path, capsys):
    out = tmp_path / "genres.csv"
    assert run("--sql", "SELECT GenreId, Name FROM Genre ORDER BY GenreId LIMIT 3", "--csv", str(out)) == 0
    assert out.read_text(encoding="utf-8").splitlines() == ["GenreId,Name", "1,Rock", "2,Jazz", "3,Metal"]
    captured = capsys.readouterr()
    assert captured.err == f"Wrote 3 rows to {out}\n"
    assert captured.out.splitlines()[0] == "GenreId | Name"  # the table is still printed


def test_csv_quotes_commas_and_leaves_null_empty(db, tmp_path):
    out = tmp_path / "odd.csv"
    assert run("--sql", "SELECT 'a,b' AS x, NULL AS y, 'say \"hi\"' AS z, 1.5 AS n", "--csv", str(out)) == 0
    with open(out, newline="", encoding="utf-8") as f:
        assert list(csv.reader(f)) == [["x", "y", "z", "n"], ["a,b", "", 'say "hi"', "1.5"]]


def test_csv_says_when_the_row_cap_cut_the_result(db, tmp_path, capsys):
    out = tmp_path / "tracks.csv"
    assert run("--sql", "SELECT TrackId FROM Track", "--max-rows", "5", "--csv", str(out)) == 0
    assert len(out.read_text().splitlines()) == 1 + 5
    assert capsys.readouterr().err == (
        f"Wrote 5 rows to {out} (the row cap cut the result off; raise --max-rows for more)\n"
    )


def test_csv_is_not_written_when_the_query_is_refused(db, tmp_path):
    out = tmp_path / "never.csv"
    with pytest.raises(SystemExit):
        run("--sql", "DELETE FROM Genre", "--csv", str(out))
    assert not out.exists()


def test_csv_needs_a_question_or_sql(db, tmp_path, capsys):
    with pytest.raises(SystemExit) as exit_info:
        run("--csv", str(tmp_path / "x.csv"))
    assert exit_info.value.code == 2
    assert "--csv needs a question or --sql" in capsys.readouterr().err


def test_explain_prints_the_query_plan(db, capsys):
    assert run("--explain", "SELECT * FROM Track WHERE TrackId = 5") == 0
    out = capsys.readouterr().out
    assert "SEARCH" in out and "PRIMARY KEY" in out


@pytest.mark.parametrize("sql, message", [
    ("DELETE FROM Genre", "Only SELECT (or WITH ... SELECT) queries are allowed."),
    ("SELECT Title FROM Albums", "OperationalError: no such table: Albums"),
])
def test_explain_reports_a_refused_or_broken_query(db, capsys, sql, message):
    with pytest.raises(SystemExit) as exit_info:
        run("--explain", sql)
    assert str(exit_info.value.code) == message
    assert capsys.readouterr().out == ""
