import sqlite3

import pytest

from t2s.db import UnsafeQueryError, check_read_only, format_result


@pytest.mark.parametrize("sql", [
    "SELECT 1",
    "select * from Track;",
    "WITH t AS (SELECT 1 AS x) SELECT x FROM t",
    "SELECT 'drop table x; delete' AS s",          # keywords inside a string are fine
    "SELECT LastName -- update comment\nFROM Customer",
    "SELECT replace(Name, 'a', 'b') FROM Artist",  # replace() function is allowed
    "SELECT Name FROM Artist ORDER BY Name OFFSET 5",  # 'set' inside 'offset' is fine
    "SELECT 'for update' AS note",
    # comments and strings can mention anything
    "SELECT 1 /* DELETE FROM Track */",
    "/* monthly report */ SELECT 1",
    "SELECT ';' AS s",
    "SELECT 'it''s; DROP TABLE Track' AS s",       # '' is an escaped quote, the string goes on
    # WITH queries that only read
    "WITH a AS (SELECT 1 AS x), b AS (SELECT x FROM a) SELECT * FROM b",
    "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n WHERE x < 3) SELECT x FROM n",
])
def test_allows_read_only(sql):
    assert check_read_only(sql)


@pytest.mark.parametrize("sql", [
    "",
    "DELETE FROM Track",
    "DROP TABLE Track",
    "UPDATE Track SET Name = 'x'",
    "INSERT INTO Genre VALUES (99, 'x')",
    "SELECT 1; DROP TABLE Track",
    "PRAGMA table_info(Track)",
    "ATTACH DATABASE 'x.db' AS x",
    "WITH x AS (SELECT 1) DELETE FROM Track",
    "WITH x AS (SELECT 1) INSERT INTO Genre SELECT 99, 'x'",
    "   \n ",
    "-- nothing but a comment",
    # a comment must not hide a write
    "/* SELECT */ DELETE FROM Track",
    "SELECT 1 /* note */; DELETE FROM Track",
    "SELECT 1 -- note\n; DELETE FROM Track",
    "SELECT 1 /* never closed ; DELETE FROM Track",
    # two statements in one string
    "SELECT 1; SELECT 2",
    "SELECT 'it''s'; DROP TABLE Track",            # the string ends before the ';'
    # Postgres / MySQL: writes, locks and file access hidden inside a SELECT
    "SELECT * INTO new_table FROM Track",
    "SELECT * FROM Track INTO OUTFILE '/tmp/x.csv'",
    "SELECT * FROM Track FOR UPDATE",
    "SELECT * FROM Track FOR NO KEY UPDATE",
    "SELECT pg_read_file('/etc/passwd')",
    "SELECT LOAD_FILE('/etc/passwd')",
    "SELECT set_config('default_transaction_read_only', 'off', false)",
    "SELECT nextval('orders_id_seq')",
    "SELECT pg_sleep(60)",
    "SELECT * FROM dblink('host=x', 'DELETE FROM t') AS t(a int)",
])
def test_blocks_unsafe(sql):
    with pytest.raises(UnsafeQueryError):
        check_read_only(sql)


def test_connection_is_read_only_even_if_guard_bypassed(db):
    with pytest.raises(sqlite3.OperationalError):
        db.conn.execute("DELETE FROM Genre")


def test_list_and_describe(db):
    tables = db.list_tables()
    assert "Track" in tables and "Invoice" in tables
    desc = db.describe_table("track")  # case-insensitive
    assert "AlbumId -> Album.AlbumId" in desc
    with pytest.raises(ValueError):
        db.describe_table("NoSuchTable")


def test_row_cap(db):
    res = db.run_query("SELECT TrackId FROM Track", max_rows=10)
    assert len(res.rows) == 10 and res.truncated
    assert "10+ rows" in format_result(res)


def test_timeout(db):
    db.timeout_s = 0.2
    slow = ("WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) "
            "SELECT COUNT(*) FROM c")
    with pytest.raises(TimeoutError):
        db.run_query(slow)
    # connection still usable afterwards
    assert db.run_query("SELECT 1").rows == [(1,)]
