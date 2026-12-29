import sqlite3

import pytest

from t2s.db import Database, QueryResult, UnsafeQueryError, check_read_only, format_plan, format_result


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
    "SELECT '--' AS dashes, Name FROM Genre",      # '--' in a string does not start a comment
    "SELECT 1 -- it's a comment\n",                # a quote in a comment does not start a string
    "SELECT `Name` FROM `Genre`",                  # backticks quote a name (MySQL, and SQLite accepts them)
    "SELECT `it's` FROM t WHERE note = 'a;b'",     # a quote inside backticks does not start a string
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
    # a comment marker inside a string is not a comment, so the ';' after it counts
    "SELECT '--'; DELETE FROM Track",
    "SELECT '/*'; DELETE FROM Track; SELECT '*/'",
    # a single quote inside a double-quoted name does not start a string
    "SELECT \"'\"; DELETE FROM Track; SELECT \"'\"",
    # nor does one inside a backtick-quoted name
    "SELECT `'`; DELETE FROM Track; SELECT `'`",
    "SELECT `a``'`; DELETE FROM Track; SELECT `'`",  # `` is an escaped backtick, the name goes on
    "SELECT `delete` FROM t",                       # a keyword inside backticks is still refused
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


def test_sqlite_bracket_names_cannot_hide_a_second_statement():
    # [name] quotes a name in SQLite, so the ' inside it does not start a string
    with pytest.raises(UnsafeQueryError, match="Only one statement"):
        check_read_only("SELECT [']; DELETE FROM Track; SELECT [']")
    with pytest.raises(UnsafeQueryError, match="Keyword 'DELETE'"):
        check_read_only("SELECT [delete] FROM t")
    assert check_read_only("SELECT [it's] FROM t WHERE note = 'a;b'")
    assert check_read_only("SELECT [Name] FROM [Genre]")


def test_brackets_are_not_quotes_outside_sqlite():
    # In PostgreSQL [ ] index an array, so the string inside them is still a string
    assert check_read_only("SELECT (ARRAY['a;b', 'c'])[1]", "postgresql")
    with pytest.raises(UnsafeQueryError, match="Only one statement"):
        check_read_only("SELECT (ARRAY['a'])[1]; DELETE FROM Track", "postgresql")


@pytest.mark.parametrize("sql", [
    # MySQL reads \' as a quote inside the string, so the string ends at the third quote
    r"SELECT '\'' INTO OUTFILE '/tmp/x' -- '",
    r"SELECT '\''; DELETE FROM Track; -- '",
    r"SELECT 'a\\\'', LOAD_FILE('/etc/passwd') -- '",
    r'SELECT "\""; DELETE FROM Track; -- "',
    # with NO_BACKSLASH_ESCAPES the backslash is plain text and the string ends at the second quote
    r"SELECT 'a\'; DELETE FROM Track; -- '",
    r"SELECT 'a\' INTO OUTFILE '/tmp/x'",
])
@pytest.mark.parametrize("dialect", ["mysql", "mariadb"])
def test_mysql_backslash_escapes_cannot_hide_sql(sql, dialect):
    with pytest.raises(UnsafeQueryError):
        check_read_only(sql, dialect)


@pytest.mark.parametrize("sql", [
    r"SELECT 'it\'s' AS s",
    r"SELECT Name FROM Artist WHERE Name = 'Guns N\' Roses'",
    r"SELECT 'C:\\temp\\' AS path, 'drop; it' AS note",
    r"SELECT 'a\nb' AS two_lines",
    r"SELECT `a\` FROM t WHERE note = 'x;y'",      # no backslash escapes inside backticks
])
def test_mysql_backslash_escapes_in_harmless_strings_are_allowed(sql):
    assert check_read_only(sql, "mysql")


@pytest.mark.parametrize("sql", [
    # MySQL drops everything from # to the end of the line, so the ' there does not start a string
    "SELECT 1 # '\n; DELETE FROM Track -- '",
    "SELECT 1 # '\n INTO OUTFILE '/tmp/x' -- '",
    "SELECT 1 #\n; DELETE FROM Track",
    "# SELECT\nDELETE FROM Track",
])
def test_mysql_hash_comments_cannot_hide_sql(sql):
    with pytest.raises(UnsafeQueryError):
        check_read_only(sql, "mysql")


def test_mysql_hash_comments_are_stripped_like_other_comments():
    assert check_read_only("SELECT Name # delete; update\nFROM Genre", "mysql")
    assert check_read_only("# monthly report\nSELECT 1", "mysql")
    assert check_read_only("SELECT '#' AS hash, 'a;b' AS s", "mysql")   # '#' in a string is not a comment


def test_hash_is_not_a_comment_outside_mysql():
    # In PostgreSQL # is an operator, so what follows it on the line is still SQL
    with pytest.raises(UnsafeQueryError, match="Only one statement"):
        check_read_only("SELECT 5 # 3; DELETE FROM Track", "postgresql")
    with pytest.raises(UnsafeQueryError, match="Only one statement"):
        check_read_only("SELECT 5 # 3; DELETE FROM Track")


@pytest.mark.parametrize("sql", [
    # MySQL reads --1 as "minus minus 1", so the rest of the line is still SQL
    "SELECT 1 --1 INTO OUTFILE '/tmp/x'",
    "SELECT 1 --1; DELETE FROM Track",
    "SELECT 1 --LOAD_FILE('/etc/passwd')",
    "SELECT 1 --\u00a01 INTO OUTFILE '/tmp/x'",    # a no-break space may or may not count as a space
])
def test_mysql_double_dash_without_a_space_is_not_a_comment(sql):
    with pytest.raises(UnsafeQueryError):
        check_read_only(sql, "mysql")


@pytest.mark.parametrize("sql", [
    "SELECT Name -- delete; update\nFROM Genre",
    "SELECT Name --\tdelete\nFROM Genre",
    "SELECT Name --\nFROM Genre",
    "SELECT 1 --",
    "SELECT 5 --3 AS eight",                        # arithmetic, and nothing unsafe in it
])
def test_mysql_double_dash_comments_and_arithmetic_are_allowed(sql):
    assert check_read_only(sql, "mysql")


def test_double_dash_always_starts_a_comment_outside_mysql():
    for dialect in ("sqlite", "postgresql"):
        assert check_read_only("SELECT 1 --1 delete; update", dialect)
        # the comment ends with the line, so the next line is SQL again
        with pytest.raises(UnsafeQueryError, match="Only one statement"):
            check_read_only("SELECT 1 --'\n; DELETE FROM Track; --'", dialect)


@pytest.mark.parametrize("sql", [
    "SELECT 1 /*! INTO OUTFILE '/tmp/x' */",
    "SELECT 1 /*!50000 INTO OUTFILE '/tmp/x' */",
    "SELECT /*! SQL_NO_CACHE */ Name FROM Genre",   # harmless here, but the checker does not judge the inside
    "SELECT 1 /*M! INTO OUTFILE '/tmp/x' */",       # MariaDB's own form
])
@pytest.mark.parametrize("dialect", ["mysql", "mariadb"])
def test_mysql_executable_comments_are_refused(sql, dialect):
    with pytest.raises(UnsafeQueryError, match=r"Comments that start with /\*! are run as SQL"):
        check_read_only(sql, dialect)


def test_text_that_looks_like_an_executable_comment_inside_a_string_is_allowed():
    assert check_read_only("SELECT '/*! not a comment */' AS s", "mysql")
    assert check_read_only("SELECT 1 /* plain comment! */", "mysql")
    # other databases read /*! ... */ as an ordinary comment
    assert check_read_only("SELECT 1 /*! INTO OUTFILE '/tmp/x' */", "postgresql")
    assert check_read_only("SELECT 1 /*! INTO OUTFILE '/tmp/x' */")


@pytest.mark.parametrize("sql", [
    "SELECT /*+ MAX_EXECUTION_TIME(0) */ COUNT(*) FROM Track a, Track b, Track c",
    "SELECT /*+ SET_VAR(max_execution_time=0) */ 1",
    "SELECT /*+SET_VAR(sql_mode='') */ 1",
])
def test_mysql_optimizer_hints_are_refused(sql):
    with pytest.raises(UnsafeQueryError, match="Optimizer hints"):
        check_read_only(sql, "mysql")


def test_a_comment_that_starts_with_a_plus_is_fine_outside_mysql():
    assert check_read_only("SELECT /*+ just a note */ 1")
    assert check_read_only("SELECT '/*+ MAX_EXECUTION_TIME(0) */' AS s", "mysql")


@pytest.mark.parametrize("sql", [
    # in an E'...' string \' is an escaped quote, so the string ends at the third quote
    r"SELECT E'\''; DELETE FROM Track; --'",
    r"SELECT E'\'', pg_read_file('/etc/passwd') --'",
    r"SELECT e'a\\\''; DELETE FROM Track; --'",
    # a plain string ends at the second quote
    r"SELECT 'a\'; DELETE FROM Track; --'",
    # a string continued on the next line keeps the E
    "SELECT E'a'\n'\\''; DELETE FROM Track; --'",
    # harmless, but spelled the ambiguous way
    r"SELECT E'it\'s' AS s",
])
def test_postgres_backslash_before_a_quote_is_refused(sql):
    with pytest.raises(UnsafeQueryError):
        check_read_only(sql, "postgresql")


def test_postgres_error_for_a_backslash_quote_says_what_to_write():
    with pytest.raises(UnsafeQueryError, match="Write '' for a quote inside a string"):
        check_read_only(r"SELECT E'it\'s' AS s", "postgresql")


@pytest.mark.parametrize("sql", [
    r"SELECT 'it''s; fine' AS s",
    r"SELECT E'line\nbreak; here' AS s",            # a backslash that is not before a quote
    r"SELECT 'C:\\temp\\' AS path, 'a;b' AS s",     # the same string either way
    r"SELECT regexp_replace(name, '\s+', ' ') FROM artist",
    r'SELECT "odd\" FROM t',                        # no escapes in a double-quoted name
])
def test_postgres_strings_without_the_ambiguous_escape_are_allowed(sql):
    assert check_read_only(sql, "postgresql")


@pytest.mark.parametrize("sql", [
    # the ' inside $$ ... $$ is plain text, so it must not open a string that hides the DELETE
    "SELECT $$'$$; DELETE FROM Track; SELECT $$'$$",
    "SELECT $q$'$q$; DELETE FROM Track; SELECT $q$'$q$",
    "SELECT $_a1$'$_a1$, pg_read_file($$/etc/passwd$$) --'",
    "SELECT $\u00e9$'$\u00e9$; DELETE FROM Track; --'",
    "SELECT $$harmless$$",
])
def test_postgres_dollar_quoted_strings_are_refused(sql):
    with pytest.raises(UnsafeQueryError, match="Dollar-quoted strings"):
        check_read_only(sql, "postgresql")


def test_a_dollar_sign_that_is_not_a_quote_is_allowed():
    assert check_read_only("SELECT '$$ and $x$' AS s, 'a;b' AS t", "postgresql")   # inside a string
    assert check_read_only("SELECT $1 + $2", "postgresql")                         # numbered parameters
    assert check_read_only("SELECT price$ FROM t", "postgresql")                   # part of a name
    # other databases have no dollar quoting
    assert check_read_only("SELECT $$ AS x", "mysql")
    assert check_read_only("SELECT $$ AS x")


@pytest.mark.parametrize("sql", [
    # PostgreSQL closes the comment at the second */, so the ' is inside it and the DELETE runs
    "SELECT 1 /* /* */ ' */ ; DELETE FROM Track --'",
    "SELECT 1 /* a /* b */ c ' */, pg_read_file('/etc/passwd') --'",
    "SELECT 1 /* /* /* */ */ ' */ ; DELETE FROM Track --'",
    # a nested comment that never closes is kept, so what is in it is still checked
    "SELECT 1 /* /* */ ; DELETE FROM Track",
])
def test_postgres_nested_comments_cannot_hide_sql(sql):
    with pytest.raises(UnsafeQueryError):
        check_read_only(sql, "postgresql")


def test_postgres_nested_comments_are_stripped_whole():
    assert check_read_only("SELECT 1 /* outer /* inner; delete */ still a comment; update */", "postgresql")
    assert check_read_only("SELECT /* a */ 1 /* b */", "postgresql")


def test_block_comments_do_not_nest_outside_postgres(db):
    # SQLite ends the comment at the first */, so the rest is SQL and really runs
    assert db.run_query("SELECT 1 /* /* */ + 1").rows == [(2,)]
    for dialect in ("sqlite", "mysql"):
        with pytest.raises(UnsafeQueryError, match="Only one statement"):
            check_read_only("SELECT 1 /* /* */ ; DELETE FROM Track /* */ */", dialect)


def test_a_backslash_is_plain_text_in_sqlite_strings(db):
    # the string is the single character \, and the query really runs
    assert db.run_query(r"SELECT '\' AS s, 'drop; it' AS note").rows == [("\\", "drop; it")]
    with pytest.raises(UnsafeQueryError, match="Only one statement"):
        check_read_only(r"SELECT '\'; DELETE FROM Track; --'")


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


def _result(n, truncated=False):
    return QueryResult(["id", "name"], [(i, f"row{i}") for i in range(n)], truncated, 1.0)


def test_format_result_shows_only_the_first_rows():
    lines = format_result(_result(8), max_display=3).splitlines()
    assert lines == [
        "id | name",
        "0 | row0",
        "1 | row1",
        "2 | row2",
        "(8 rows, showing first 3)",
    ]


def test_format_result_default_display_limit_is_50():
    lines = format_result(_result(60)).splitlines()
    assert len(lines) == 1 + 50 + 1  # header, rows, footer
    assert lines[-2] == "49 | row49"
    assert lines[-1] == "(60 rows, showing first 50)"


@pytest.mark.parametrize("n", [0, 1, 3])
def test_format_result_no_note_when_everything_fits(n):
    lines = format_result(_result(n), max_display=3).splitlines()
    assert len(lines) == 1 + n + 1
    assert lines[-1] == f"({n} rows)"


def test_format_result_capped_and_cut_for_display():
    # the row cap dropped rows in the database layer, and the display cuts again
    out = format_result(_result(8, truncated=True), max_display=3)
    assert out.splitlines()[-1] == "(8+ rows, showing first 3)"
    assert "row3" not in out


def test_format_result_prints_null_for_none():
    res = QueryResult(["a", "b"], [(None, 0), ("", None)], False, 1.0)
    assert format_result(res).splitlines()[1:3] == ["NULL | 0", " | NULL"]


def test_timeout(db):
    db.timeout_s = 0.2
    slow = ("WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) "
            "SELECT COUNT(*) FROM c")
    # the message gives the real limit, not "0s"
    with pytest.raises(TimeoutError, match=r"Query exceeded 0\.2s timeout\."):
        db.run_query(slow)
    # connection still usable afterwards
    assert db.run_query("SELECT 1").rows == [(1,)]


@pytest.mark.parametrize("name", ["my #1 data.db", "50%25 off.db", "what?.db"])
def test_opens_a_file_whose_name_has_uri_characters(tmp_path, name):
    path = tmp_path / name
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE notes (id INTEGER)")
    conn.commit()
    conn.close()

    database = Database(path)
    try:
        assert database.list_tables() == ["notes"]
    finally:
        database.close()


def test_explain_shows_how_a_query_would_run(db):
    # the exact wording differs between SQLite versions, so only the stable parts are checked
    by_key = db.explain("SELECT * FROM Track WHERE TrackId = 5")
    assert "SEARCH" in by_key and "PRIMARY KEY" in by_key
    full_scan = db.explain("SELECT * FROM Track WHERE Composer = 'x'")
    assert "SCAN" in full_scan and "PRIMARY KEY" not in full_scan


def test_explain_does_not_run_the_query(db):
    db.timeout_s = 0.2
    endless = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) SELECT COUNT(*) FROM c"
    assert db.explain(endless)  # running it would hit the timeout, as test_timeout shows


@pytest.mark.parametrize("sql", ["DELETE FROM Genre", "SELECT 1; DROP TABLE Genre", ""])
def test_explain_refuses_what_run_query_refuses(db, sql):
    with pytest.raises(UnsafeQueryError):
        db.explain(sql)
    assert db.run_query("SELECT COUNT(*) FROM Genre").rows == [(25,)]


def test_explain_of_a_query_with_a_mistake_is_the_databases_error(db):
    with pytest.raises(sqlite3.OperationalError, match="no such table: Albums"):
        db.explain("SELECT Title FROM Albums")


def test_format_plan_indents_a_step_under_the_step_it_belongs_to():
    rows = [
        (2, 0, 216, "SCAN Track"),
        (7, 0, 0, "SCALAR SUBQUERY 1"),
        (12, 7, 216, "SCAN Track"),
        (20, 12, 0, "USE TEMP B-TREE"),
        (30, 0, 0, "USE TEMP B-TREE FOR ORDER BY"),
    ]
    assert format_plan(rows).splitlines() == [
        "SCAN Track",
        "SCALAR SUBQUERY 1",
        "  SCAN Track",
        "    USE TEMP B-TREE",
        "USE TEMP B-TREE FOR ORDER BY",
    ]
    assert format_plan([]) == ""
