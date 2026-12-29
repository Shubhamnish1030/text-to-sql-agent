"""Tests for the question history file."""

import json
from datetime import datetime, timezone

from t2s.agent import AgentResult
from t2s.db import QueryResult
from t2s.history import append_history, history_entry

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
