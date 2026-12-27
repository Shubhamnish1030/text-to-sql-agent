"""Checks on the eval question file itself -- no API key or network needed."""

import json

from conftest import ROOT

QUESTIONS = json.loads((ROOT / "evals" / "questions.json").read_text())


def test_ids_are_unique_and_in_order():
    ids = [q["id"] for q in QUESTIONS]
    assert ids == [f"q{n:02d}" for n in range(1, len(QUESTIONS) + 1)]


def test_every_question_has_a_known_level():
    assert {q["level"] for q in QUESTIONS} <= {"easy", "medium", "hard"}


def test_every_reference_query_runs_and_returns_rows(db):
    for q in QUESTIONS:
        result = db.run_query(q["gold_sql"], max_rows=10_000)
        assert result.rows, f"{q['id']} returned nothing"
        assert not result.truncated, f"{q['id']} hit the row cap"
