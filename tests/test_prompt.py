"""The system prompt must name the SQL dialect of the database in use."""

import pytest

from t2s import ServerDatabase
from t2s.agent import TextToSQLAgent, system_prompt

OTHER_LABELS = {"SQLite", "PostgreSQL", "MySQL"}


def _prompt_for(database):
    # client=object(): the prompt is built in __init__, no API call is made
    return TextToSQLAgent(database, client=object()).system


def _assert_names_only(prompt, label):
    assert f"writing {label} queries" in prompt
    assert f"{label} dialect only" in prompt
    for other in OTHER_LABELS - {label}:
        if other not in label:  # "MySQL" is part of "MySQL/MariaDB"
            assert other not in prompt


def test_sqlite_database_gets_a_sqlite_prompt(db):
    _assert_names_only(_prompt_for(db), "SQLite")


@pytest.mark.parametrize("url, label", [
    ("postgresql+psycopg://u:p@localhost/shop", "PostgreSQL"),
    ("mysql+pymysql://u:p@localhost/shop", "MySQL"),
    ("mariadb+pymysql://u:p@localhost/shop", "MySQL/MariaDB"),
])
def test_server_database_gets_its_own_dialect(url, label):
    database = ServerDatabase(url)  # building the handle does not connect
    try:
        _assert_names_only(_prompt_for(database), label)
    finally:
        database.close()


def test_default_prompt_is_sqlite():
    assert system_prompt() == system_prompt("SQLite")


def test_prompt_has_no_unfilled_placeholders():
    prompt = system_prompt("PostgreSQL")
    assert "{" not in prompt and "}" not in prompt
