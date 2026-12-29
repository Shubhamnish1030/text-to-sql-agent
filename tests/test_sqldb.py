"""PostgreSQL / MySQL backend tests that need no server."""

import pytest

from conftest import DB_PATH
from t2s import Database, ServerDatabase, open_database
from t2s.sqldb import _is_timeout


class QueryCanceled(Exception):
    """Stands in for psycopg's error of the same name."""


@pytest.mark.parametrize("error", [
    QueryCanceled("canceling statement due to statement timeout"),
    Exception("ERROR: canceling statement due to statement timeout"),
    Exception(3024, "Query execution was interrupted, maximum statement execution time exceeded"),
    Exception("Maximum statement execution time exceeded"),
])
def test_timeout_errors_are_recognised(error):
    assert _is_timeout(error)


@pytest.mark.parametrize("error", [
    Exception(1146, "Table 'shop.nope' doesn't exist"),
    Exception('relation "nope" does not exist'),
    ValueError("bad value"),
])
def test_other_errors_are_not_timeouts(error):
    assert not _is_timeout(error)


def test_an_error_without_arguments_is_not_a_timeout():
    # Exception() has empty args; this used to raise IndexError and hide the real error
    assert not _is_timeout(Exception())


def test_a_file_path_opens_the_sqlite_backend(db):
    database = open_database(str(DB_PATH), timeout_s=2)
    try:
        assert isinstance(database, Database)
        assert database.timeout_s == 2 and database.label == "chinook.db"
    finally:
        database.close()


@pytest.mark.parametrize("url, dialect, label", [
    ("postgresql+psycopg://reader:secret@db.example.com:5432/shop", "postgresql", "shop (PostgreSQL at db.example.com)"),
    ("mysql+pymysql://reader:secret@db.example.com/shop", "mysql", "shop (MySQL at db.example.com)"),
])
def test_a_url_opens_the_server_backend(url, dialect, label):
    database = open_database(url, timeout_s=2, schema="sales")  # building the handle does not connect
    try:
        assert isinstance(database, ServerDatabase)
        assert database.dialect == dialect and database.timeout_s == 2 and database.schema == "sales"
        assert database.label == label
        assert "secret" not in database.label  # the label is shown to users, so no password in it
    finally:
        database.close()


def test_a_url_for_another_database_is_rejected():
    with pytest.raises(ValueError, match="Unsupported database 'oracle'. Use postgresql or mysql."):
        open_database("oracle://reader:secret@db.example.com/shop")


def test_the_server_backend_checks_queries_for_its_own_dialect(monkeypatch):
    seen = []

    def fake_check(sql, dialect="sqlite"):
        seen.append(dialect)
        raise ValueError("stop before connecting")

    monkeypatch.setattr("t2s.sqldb.check_read_only", fake_check)
    for url in ("mysql+pymysql://u:p@db.example.com/shop", "postgresql+psycopg://u:p@db.example.com/shop"):
        database = open_database(url)
        try:
            with pytest.raises(ValueError, match="stop before connecting"):
                database.run_query("SELECT 1")
        finally:
            database.close()
    assert seen == ["mysql", "postgresql"]


class FakeInspector:
    """Stands in for SQLAlchemy's inspector, so schema methods can be tested without a server."""

    def __init__(self):
        self.asked = []

    def get_columns(self, table, schema=None):
        self.asked.append(("columns", table, schema))
        return [{"name": "id", "type": "INTEGER"}, {"name": "customer_id", "type": "INTEGER"}]

    def get_foreign_keys(self, table, schema=None):
        self.asked.append(("foreign keys", table, schema))
        return [
            {"constrained_columns": ["customer_id"], "referred_table": "customers", "referred_columns": ["id"]},
            # a key over two columns gives one entry for each column
            {"constrained_columns": ["region", "store"], "referred_table": "stores", "referred_columns": ["region", "code"]},
        ]


@pytest.fixture
def server_db(monkeypatch):
    database = open_database("postgresql+psycopg://u:p@db.example.com/shop", schema="sales")
    database._tables = ["customers", "orders"]  # what list_tables would have read from the server
    inspector = FakeInspector()
    monkeypatch.setattr(database, "_inspector", lambda: inspector)
    database.inspector = inspector
    yield database
    database.close()


def test_server_column_names_come_from_the_inspector(server_db):
    assert server_db.column_names("Orders") == ["id", "customer_id"]
    # the real table name and the chosen schema are what the server is asked about
    assert server_db.inspector.asked == [("columns", "orders", "sales")]
    with pytest.raises(ValueError, match="Unknown table 'refunds'"):
        server_db.column_names("refunds")


def test_server_foreign_keys_come_from_the_inspector(server_db):
    assert server_db.foreign_keys("orders") == [
        ("customer_id", "customers", "id"),
        ("region", "stores", "region"),
        ("store", "stores", "code"),
    ]
    assert server_db.inspector.asked == [("foreign keys", "orders", "sales")]


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self.description = [(name,) for name in conn.columns]

    def execute(self, sql):
        self.conn.executed.append(sql)

    def fetchmany(self, n):
        return self.conn.rows[:n]

    def close(self):
        pass


class FakeConnection:
    """Stands in for a DB-API connection: records the SQL and hands back prepared rows."""

    def __init__(self, columns, rows):
        self.columns, self.rows = columns, rows
        self.executed = []
        self.rolled_back = self.closed = False

    def cursor(self):
        return FakeCursor(self)

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


def _with_fake_connection(monkeypatch, url, columns, rows):
    database = open_database(url)
    conn = FakeConnection(columns, rows)
    monkeypatch.setattr(database.engine, "raw_connection", lambda: conn)
    return database, conn


def test_server_run_query_sends_the_checked_sql_and_ends_the_transaction(monkeypatch):
    database, conn = _with_fake_connection(
        monkeypatch, "postgresql+psycopg://u:p@db.example.com/shop", ["id"], [(1,), (2,), (3,)]
    )
    result = database.run_query("SELECT id FROM orders;", max_rows=2)
    assert conn.executed == ["SELECT id FROM orders"]
    assert result.columns == ["id"] and result.rows == [(1,), (2,)] and result.truncated
    assert conn.rolled_back and conn.closed
    database.close()


def test_postgres_explain_joins_the_plan_lines(monkeypatch):
    plan = [("Seq Scan on orders  (cost=0.00..18.50 rows=850 width=4)",), ("  Filter: (total > 10)",)]
    database, conn = _with_fake_connection(
        monkeypatch, "postgresql+psycopg://u:p@db.example.com/shop", ["QUERY PLAN"], plan
    )
    assert database.explain("SELECT id FROM orders WHERE total > 10") == (
        "Seq Scan on orders  (cost=0.00..18.50 rows=850 width=4)\n  Filter: (total > 10)"
    )
    assert conn.executed == ["EXPLAIN SELECT id FROM orders WHERE total > 10"]
    database.close()


def test_mysql_explain_is_shown_as_a_table(monkeypatch):
    database, conn = _with_fake_connection(
        monkeypatch, "mysql+pymysql://u:p@db.example.com/shop", ["id", "table", "type", "rows"], [(1, "orders", "ALL", 850)]
    )
    assert database.explain("SELECT id FROM orders").splitlines() == [
        "id | table | type | rows",
        "1 | orders | ALL | 850",
        "(1 rows)",
    ]
    assert conn.executed == ["EXPLAIN SELECT id FROM orders"]
    database.close()


@pytest.mark.parametrize("sql", ["DELETE FROM orders", "SELECT 1; DROP TABLE orders", "ANALYZE SELECT 1"])
def test_server_explain_refuses_anything_but_one_select(monkeypatch, sql):
    database, conn = _with_fake_connection(monkeypatch, "mysql+pymysql://u:p@db.example.com/shop", [], [])
    with pytest.raises(ValueError):  # UnsafeQueryError is a ValueError
        database.explain(sql)
    assert conn.executed == []  # nothing reached the server
    database.close()
