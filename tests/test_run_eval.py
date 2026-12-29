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


def run(tmp_path, monkeypatch, *extra, questions_list=ONE_QUESTION, agent=FakeAgent):
    questions = tmp_path / "questions.json"
    questions.write_text(json.dumps(questions_list))
    monkeypatch.setattr(run_eval, "TextToSQLAgent", agent)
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


THREE_LEVELS = [
    {"id": "q01", "level": "easy", "question": "How many genres?", "gold_sql": GOLD},
    {"id": "q02", "level": "hard", "question": "Count the genres.", "gold_sql": GOLD},
    {"id": "q03", "level": "medium", "question": "Number of genres?", "gold_sql": GOLD},
    {"id": "q04", "level": "hard", "question": "Genre count?", "gold_sql": GOLD},
]


def test_level_runs_only_the_questions_of_that_level(db, tmp_path, monkeypatch):
    out = tmp_path / "run.json"
    assert run(tmp_path, monkeypatch, "--level", "hard", "--output", str(out), questions_list=THREE_LEVELS) == 0
    assert [r["id"] for r in json.loads(out.read_text())["results"]] == ["q02", "q04"]


def test_level_and_limit_work_together(db, tmp_path, monkeypatch):
    # the limit counts questions of the chosen level, not questions in the file
    out = tmp_path / "run.json"
    args = ["--level", "hard", "--limit", "1", "--output", str(out)]
    assert run(tmp_path, monkeypatch, *args, questions_list=THREE_LEVELS) == 0
    assert [r["id"] for r in json.loads(out.read_text())["results"]] == ["q02"]


def test_an_unknown_level_is_rejected(tmp_path, monkeypatch, capsys):
    with pytest.raises(SystemExit) as exit_info:
        run(tmp_path, monkeypatch, "--level", "extreme")
    assert exit_info.value.code == 2
    assert "--level" in capsys.readouterr().err


class WrongAgent(FakeAgent):
    def ask(self, question):
        return NS(sql="SELECT COUNT(*) FROM Artist", answer="275", steps=[], input_tokens=10, output_tokens=5)


def test_a_failed_question_prints_both_queries(db, tmp_path, monkeypatch, capsys):
    out = tmp_path / "run.json"
    assert run(tmp_path, monkeypatch, "--output", str(out), agent=WrongAgent) == 1

    printed = capsys.readouterr().out
    assert "FAIL  q01 [easy] How many genres?" in printed
    assert "predicted: SELECT COUNT(*) FROM Artist" in printed
    assert f"reference: {GOLD}" in printed
    assert "Execution accuracy: 0/1 = 0%" in printed


def test_a_passed_question_prints_no_queries(db, tmp_path, monkeypatch, capsys):
    assert run(tmp_path, monkeypatch, "--output", str(tmp_path / "run.json")) == 0
    printed = capsys.readouterr().out
    assert "PASS  q01" in printed
    assert "predicted:" not in printed and "reference:" not in printed


class NoAgent:
    def __init__(self, db, **kw):
        raise AssertionError("--check must not create the agent")


def test_check_runs_only_the_reference_queries(db, tmp_path, monkeypatch, capsys):
    questions = [
        {"id": "q01", "level": "easy", "question": "How many genres?", "gold_sql": GOLD},
        {"id": "q02", "level": "hard", "question": "Genres?", "gold_sql": "SELECT GenreId, Name FROM Genre"},
    ]
    assert run(tmp_path, monkeypatch, "--check", questions_list=questions, agent=NoAgent) == 0
    assert capsys.readouterr().out.splitlines() == [
        "ok    q01 [easy] 1 rows, 1 columns",
        "ok    q02 [hard] 25 rows, 2 columns",
        "",
        "2/2 reference queries are usable",
    ]
    assert not (tmp_path / "results").exists()  # no results file is written


def test_check_reports_reference_queries_that_cannot_be_scored_against(db, tmp_path, monkeypatch, capsys):
    questions = [
        {"id": "q01", "level": "easy", "question": "ok", "gold_sql": GOLD},
        {"id": "q02", "level": "easy", "question": "typo", "gold_sql": "SELECT Nme FROM Genre"},
        {"id": "q03", "level": "easy", "question": "empty", "gold_sql": "SELECT Name FROM Genre WHERE GenreId < 0"},
        {"id": "q04", "level": "easy", "question": "write", "gold_sql": "DELETE FROM Genre"},
    ]
    assert run(tmp_path, monkeypatch, "--check", questions_list=questions, agent=NoAgent) == 1
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("ok    q01")
    assert lines[1] == "BAD   q02 [easy] OperationalError: no such column: Nme"
    assert lines[2] == "BAD   q03 [easy] returns no rows"
    assert lines[3] == "BAD   q04 [easy] UnsafeQueryError: Only SELECT (or WITH ... SELECT) queries are allowed."
    assert lines[-1] == "1/4 reference queries are usable"


def test_check_respects_the_question_filters(db, tmp_path, monkeypatch, capsys):
    questions = [
        {"id": "q01", "level": "easy", "question": "a", "gold_sql": GOLD},
        {"id": "q02", "level": "hard", "question": "b", "gold_sql": GOLD},
    ]
    assert run(tmp_path, monkeypatch, "--check", "--level", "hard", questions_list=questions, agent=NoAgent) == 0
    out = capsys.readouterr().out
    assert "q02" in out and "q01" not in out and "1/1 reference queries" in out


def test_check_passes_on_the_real_question_file(db, monkeypatch, capsys):
    monkeypatch.setattr(run_eval, "TextToSQLAgent", NoAgent)
    assert run_eval.main(["--db", str(DB_PATH), "--check"]) == 0
    total = len(json.loads((ROOT / "evals" / "questions.json").read_text()))
    assert f"{total}/{total} reference queries are usable" in capsys.readouterr().out
