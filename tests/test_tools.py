"""Tests for the tool dispatcher."""

import pytest

from t2s.tools import TOOLS, ToolError, execute_tool


def test_unknown_tool_name_is_a_tool_error(db):
    with pytest.raises(ToolError) as error:
        execute_tool(db, "drop_table", {"table": "Genre"})
    message = str(error.value)
    assert "Unknown tool 'drop_table'" in message
    # the message lists the real tools, so the model can pick one and retry
    for tool in TOOLS:
        assert tool["name"] in message


def test_unknown_tool_name_does_not_touch_the_database(db):
    with pytest.raises(ToolError):
        execute_tool(db, "run_sql", {"sql": "DELETE FROM Genre"})
    assert db.run_query("SELECT COUNT(*) FROM Genre").rows == [(25,)]


@pytest.mark.parametrize("name", ["", "LIST_TABLES", "list_tables "])
def test_tool_names_must_match_exactly(db, name):
    with pytest.raises(ToolError, match="Unknown tool"):
        execute_tool(db, name, {})
