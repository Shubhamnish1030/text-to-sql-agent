"""Tests for the question history file."""

import json
from datetime import datetime, timezone

import pytest

from t2s.agent import AgentResult
from t2s.db import QueryResult
from t2s.__main__ import main
from t2s.history import append_history, format_entry, history_entry, read_history

WHEN = datetime(2026, 12, 30, 9, 15, 0, tzinfo=timezone.utc)


def answered():
    return AgentResult(
        question="How many genres?",
        answer="There are 25 genres.",
        sql="SELECT COUNT(*) FROM Genre",
        result=QueryResult(["COUNT(*)"], [(25,)], False, 1.2),
        input_tokens=300,
        output_tokens=40,
        turns=3,
    )


def test_an_entry_keeps_the_question_answer_and_sql_but_not_the_rows():
    assert history_entry(answered(), "chinook.db", WHEN) == {
        "time": "2026-12-30T09:15:00+00:00",
        "database": "chinook.db",
        "question": "How many genres?",
        "ok": True,
        "answer": "There are 25 genres.",
        "sql": "SELECT COUNT(*) FROM Genre",
        "rows": 1,
        "model_calls": 3,
        "input_tokens": 300,
        "output_tokens": 40,
    }


def test_an_entry_for_a_question_without_a_result():
    res = AgentResult(question="What is love?", answer="The model declined to answer this request.", ok=False, turns=1)
    entry = history_entry(res, "chinook.db", WHEN)
    assert entry["ok"] is False and entry["sql"] is None and entry["rows"] is None


def test_the_time_has_a_utc_offset_when_none_is_given():
    stamp = history_entry(answered(), "chinook.db")["time"]
    assert datetime.fromisoformat(stamp).tzinfo is not None


def test_entries_are_added_one_per_line_and_the_folder_is_created(tmp_path):
    path = tmp_path / "logs" / "history.jsonl"
    append_history(path, answered(), "chinook.db", WHEN)
    second = answered()
    second.question = "Wie viele Genres? \u00e4\u00f6\u00fc"
    append_history(path, second, "chinook.db", WHEN)

    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["question"] == "How many genres?"
    assert "\u00e4\u00f6\u00fc" in lines[1]  # kept readable, not written as \\u escapes
    assert json.loads(lines[1])["question"] == second.question


def test_a_line_break_in_an_answer_does_not_break_the_file(tmp_path):
    path = tmp_path / "history.jsonl"
    res = answered()
    res.answer = "Two lines:\nRock\nJazz"
    append_history(path, res, "chinook.db", WHEN)
    assert len(path.read_text().splitlines()) == 1
    assert json.loads(path.read_text())["answer"] == "Two lines:\nRock\nJazz"


def test_read_history_returns_the_entries_oldest_first(tmp_path):
    path = tmp_path / "history.jsonl"
    for n in range(1, 6):
        res = answered()
        res.question = f"question {n}"
        append_history(path, res, "chinook.db", WHEN)
    assert [e["question"] for e in read_history(path)] == [f"question {n}" for n in range(1, 6)]
    assert [e["question"] for e in read_history(path, last=2)] == ["question 4", "question 5"]
    assert len(read_history(path, last=50)) == 5


def test_read_history_of_a_missing_file_is_empty(tmp_path):
    assert read_history(tmp_path / "nope.jsonl") == []


def test_read_history_skips_lines_that_are_not_entries(tmp_path):
    path = tmp_path / "history.jsonl"
    append_history(path, answered(), "chinook.db", WHEN)
    with open(path, "a") as f:
        f.write('{"question": "cut off in the mid\n\n[1, 2]\n')
    append_history(path, answered(), "chinook.db", WHEN)
    assert len(read_history(path)) == 2


def test_format_entry_shows_when_what_sql_and_answer():
    entry = history_entry(answered(), "chinook.db", WHEN)
    entry["sql"] = "SELECT COUNT(*)\n  FROM Genre"
    assert format_entry(entry).splitlines() == [
        "2026-12-30 09:15  chinook.db  How many genres?",
        "    SELECT COUNT(*) FROM Genre",  # on one line, however it was written
        "    There are 25 genres.",
    ]


def test_format_entry_marks_a_question_that_got_no_answer():
    res = AgentResult(question="What is love?", answer="", ok=False)
    assert format_entry(history_entry(res, "chinook.db", WHEN)) == "2026-12-30 09:15  chinook.db  What is love?  [no answer]"


def test_show_history_prints_the_last_entries_without_opening_the_database(tmp_path, capsys):
    path = tmp_path / "history.jsonl"
    for n in range(1, 4):
        res = answered()
        res.question = f"question {n}"
        append_history(path, res, "chinook.db", WHEN)
    # the database path does not exist, which shows it is never opened
    assert main(["--db", str(tmp_path / "none.db"), "--history", str(path), "--show-history", "2"]) == 0
    out = capsys.readouterr().out
    assert "question 1" not in out and out.index("question 2") < out.index("question 3")
    assert out.count("SELECT COUNT(*) FROM Genre") == 2


def test_show_history_with_an_empty_history_says_so(tmp_path, capsys):
    path = tmp_path / "history.jsonl"
    assert main(["--history", str(path), "--show-history", "5"]) == 0
    assert capsys.readouterr().out == f"No history in {path}.\n"


def test_show_history_needs_a_history_file(capsys):
    with pytest.raises(SystemExit) as exit_info:
        main(["--show-history", "5"])
    assert exit_info.value.code == 2
    assert "--show-history needs --history FILE" in capsys.readouterr().err
