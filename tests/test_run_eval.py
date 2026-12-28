"""Eval-runner tests with a fake agent -- no API key or network needed."""

import importlib.util
import json
from types import SimpleNamespace as NS

import pytest

from conftest import DB_PATH, ROOT

spec = importlib.util.spec_from_file_location("run_eval", ROOT / "evals" / "run_eval.py")
run_eval = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_eval)

GOLD = "SELECT COUNT(*) FROM Genre"


class FakeAgent:
    def __init__(self, db, **kw):
        pass

    def ask(self, question):
        return NS(sql=GOLD, answer="25", steps=[1, 2], input_tokens=10, output_tokens=5)


ONE_QUESTION = [{"id": "q01", "level": "easy", "question": "How many genres?", "gold_sql": GOLD}]


def run(tmp_path, monkeypatch, *extra, questions_list=ONE_QUESTION):
    questions = tmp_path / "questions.json"
    questions.write_text(json.dumps(questions_list))
    monkeypatch.setattr(run_eval, "TextToSQLAgent", FakeAgent)
    return run_eval.main(["--db", str(DB_PATH), "--questions", str(questions), *extra])


def test_output_saves_each_result_to_the_given_file(db, tmp_path, monkeypatch):
    out = tmp_path / "nested" / "run.json"
    assert run(tmp_path, monkeypatch, "--output", str(out)) == 0

    saved = json.loads(out.read_text())
    assert saved["accuracy"] == 1.0
    assert [(r["id"], r["pass"], r["predicted_sql"], r["answer"], r["tool_calls"]) for r in saved["results"]] == [
        ("q01", True, GOLD, "25", 2)
    ]


def test_without_output_results_go_to_the_results_folder(db, tmp_path, monkeypatch):
    (tmp_path / "evals").mkdir()
    monkeypatch.setattr(run_eval, "ROOT", tmp_path)
    assert run(tmp_path, monkeypatch) == 0
    assert len(list((tmp_path / "evals" / "results").glob("*.json"))) == 1


def test_an_unknown_id_is_an_error(db, tmp_path, monkeypatch, capsys):
    with pytest.raises(SystemExit) as exit_info:
        run(tmp_path, monkeypatch, "--ids", "q01", "q99", "--output", str(tmp_path / "run.json"))
    assert exit_info.value.code == 2
    assert "unknown question id: q99" in capsys.readouterr().err
    assert not (tmp_path / "run.json").exists()  # nothing was run


def test_an_empty_question_file_exits_with_a_message(db, tmp_path, monkeypatch):
    with pytest.raises(SystemExit) as exit_info:
        run(tmp_path, monkeypatch, questions_list=[])
    assert "No questions to run" in str(exit_info.value.code)
