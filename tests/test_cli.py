"""Tests for the CLI options that never call the model."""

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
