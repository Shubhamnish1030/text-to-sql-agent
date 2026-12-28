from t2s.agent import AgentResult
from t2s.db import QueryResult
from t2s.slack_bot import _clean, render_blocks, render_table


def test_table_alignment_and_truncation():
    rows = [(i, "x" * 60) for i in range(20)]
    out = render_table(["id", "name"], rows).splitlines()
    assert out[0].startswith("id") and set(out[1]) <= {"-", " "}
    assert len(out) == 2 + 15 + 1 and out[-1] == "... 5 more rows"
    assert out[2].endswith("x" * 39 + "…")


def test_blocks_include_answer_table_and_sql():
    res = AgentResult(question="q", answer="Rock wins.", sql="SELECT 1",
                      result=QueryResult(["genre", "n"], [("Rock", 1297), ("Latin", 579)], False, 1.0))
    blocks = render_blocks(res)
    texts = [b.get("text", {}).get("text", "") for b in blocks]
    assert texts[0] == "Rock wins." and "Latin" in texts[1] and "SELECT 1" in texts[2]
    assert blocks[-1]["type"] == "context"


def test_clean_strips_mentions():
    assert _clean("<@U123ABC> top customers?") == "top customers?"


def _texts(blocks):
    return [b["text"]["text"] for b in blocks if b["type"] == "section"]


def test_one_row_result_gets_no_table():
    # a single value is already quoted in the answer, so a one-row table would only repeat it
    res = AgentResult(question="q", answer="There are 25 genres.", sql="SELECT COUNT(*) FROM Genre",
                      result=QueryResult(["n"], [(25,)], False, 1.0))
    assert _texts(render_blocks(res)) == ["There are 25 genres.", "*SQL used*\n```SELECT COUNT(*) FROM Genre```"]


def test_answer_without_sql_is_just_the_answer_and_the_footer():
    blocks = render_blocks(AgentResult(question="q", answer="The model declined to answer this request.", ok=False))
    assert [b["type"] for b in blocks] == ["section", "context"]


def test_footer_counts_steps_and_warns_when_not_ok():
    ok = AgentResult(question="q", answer="a", steps=[object(), object(), object()])
    assert render_blocks(ok)[-1]["elements"][0]["text"] == "3 steps · read-only query"

    failed = AgentResult(question="q", answer="a", ok=False)
    assert render_blocks(failed)[-1]["elements"][0]["text"] == ":warning: not fully answered · 0 steps · read-only query"


def test_long_text_is_cut_to_fit_a_slack_block():
    # render_blocks cuts the answer, the table and the SQL so no block goes over 3000 characters
    wide = QueryResult([f"column_{i}" for i in range(80)], [tuple(["y" * 40] * 80)] * 15, False, 1.0)
    res = AgentResult(question="q", answer="a" * 5000, sql="SELECT " + "x, " * 2000 + "1", result=wide)
    texts = _texts(render_blocks(res))
    assert len(texts) == 3
    assert all(len(t) <= 3000 for t in texts)


def test_table_shows_null_and_handles_no_rows():
    assert render_table(["id", "name"], [(1, None)]).splitlines() == ["id  name", "--  ----", "1   NULL"]
    assert render_table(["id", "name"], []).splitlines() == ["id  name", "--  ----"]


def test_clean_handles_missing_text_and_several_mentions():
    assert _clean(None) == ""
    assert _clean("<@U123ABC>") == ""
    assert _clean("<@U123ABC> ask <@U999ZZZ> too") == "ask  too"
