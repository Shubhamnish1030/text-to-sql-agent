"""Read-only database access with safety guards.

Three layers of defence keep the agent from changing data:
1. The SQLite file is opened with ``mode=ro`` and ``PRAGMA query_only`` -- the
   engine itself refuses writes.
2. ``check_read_only`` rejects anything that is not a single SELECT/WITH
   statement before it reaches the engine. It reads quotes and comments the
   way the query's own database does (SQLite, MySQL or PostgreSQL).
3. Every query gets a row cap and a wall-clock timeout so a bad query cannot
   hang the app or flood the model's context.
"""

from __future__ import annotations

import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

DEFAULT_MAX_ROWS = 200
DEFAULT_TIMEOUT_S = 5.0

_FORBIDDEN = re.compile(
    r"\b(insert|update|delete|drop|alter|create|attach|detach|pragma|vacuum|"
    r"reindex|truncate|grant|revoke|begin|commit|rollback|savepoint|"
    # Clauses/functions that write files, take locks, change settings or reach
    # outside the database even inside a SELECT (Postgres / MySQL).
    r"into|outfile|dumpfile|load_file|copy|set|lock|call|exec|execute|handler|"
    r"pg_read_file|pg_read_binary_file|pg_ls_dir|pg_stat_file|lo_import|lo_export|"
    r"dblink|dblink_exec|set_config|setval|nextval|pg_terminate_backend|"
    r"pg_cancel_backend|pg_sleep|sleep|benchmark)\b"
    r"|\bfor\s+(?:update|share|no\s+key\s+update|key\s+share)\b",
    re.IGNORECASE,
)


_MYSQL_DIALECTS = ("mysql", "mariadb")
# The opening of a PostgreSQL dollar-quoted string: $$ or $tag$. Any character
# outside ASCII can be part of the tag.
_DOLLAR_QUOTE = re.compile(r"\$(?:[A-Za-z_\u0080-\U0010ffff][A-Za-z0-9_\u0080-\U0010ffff]*)?\$")


class UnsafeQueryError(ValueError):
    """Raised when a query is not a single read-only statement."""


def _closing_quote(sql: str, start: int, backslash: bool = False) -> int:
    """Index of the quote that closes the one at ``start``, or -1 if it never closes.

    A doubled quote ('', "" or ``) is an escaped quote, so the text goes on after it.
    With ``backslash`` set, a backslash also escapes the character after it, as
    in MySQL strings (never in backtick-quoted names).
    """
    quote = sql[start]
    i = start + 1
    while i < len(sql):
        if backslash and sql[i] == "\\" and quote != "`":
            i += 2  # the escaped character, whatever it is, stays inside
            continue
        if sql[i] == quote:
            if sql[i + 1 : i + 2] == quote:
                i += 2  # escaped quote, still inside
                continue
            return i
        i += 1
    return -1


def _comment_end(sql: str, start: int, nested: bool) -> int:
    """Index of the ``*/`` that closes the ``/*`` at ``start``, or -1 if it never closes.

    PostgreSQL lets block comments nest, so there a ``/*`` inside the comment
    needs its own ``*/`` before the outer one can close.
    """
    if not nested:
        return sql.find("*/", start + 2)
    depth = 0
    i = start
    while i < len(sql):
        if sql.startswith("/*", i):
            depth += 1
            i += 2
        elif sql.startswith("*/", i):
            depth -= 1
            if depth == 0:
                return i
            i += 2
        else:
            i += 1
    return -1


def _starts_dash_comment(sql: str, i: int, dialect: str) -> bool:
    """True if a ``--`` comment starts at ``i``.

    MySQL only takes ``--`` as a comment when a space or a control character
    (or the end of the query) follows. ``1 --1`` is arithmetic there, and what
    comes after it on the line still runs.
    """
    if not sql.startswith("--", i):
        return False
    if dialect not in _MYSQL_DIALECTS:
        return True
    after = sql[i + 2 : i + 3]
    if after == "" or after in " \t\n\v\f\r" or ord(after) < 32 or ord(after) == 127:
        return True
    if ord(after) > 127:
        # Whether a byte outside ASCII counts as a space depends on the connection's character set.
        raise UnsafeQueryError("Put a space after '--' to start a comment.")
    return False


def _strip_comments_and_literals(sql: str, dialect: str = "sqlite", backslash: bool = False) -> str:
    """Remove comments and blank out string literals, so the checks only see real SQL.

    The text is read once from left to right, because what a character means
    depends on where it is: ``--`` inside a string is not a comment, and a quote
    inside a comment does not start a string. Anything that never closes (a
    string, a quoted name or a /* comment) is kept as it is, so the checks
    still see what comes after it.

    ``dialect`` matters because the databases do not agree on what quotes a
    name or starts a comment: ``[name]`` is a name in SQLite only, and ``#``
    starts a comment in MySQL only, where ``--`` needs a space after it. ``backslash`` reads ``\\'`` inside a
    string as an escaped quote instead of the end of the string.
    """
    out = []
    i = 0
    while i < len(sql):
        if _starts_dash_comment(sql, i, dialect) or (sql[i] == "#" and dialect in _MYSQL_DIALECTS):
            # '#' starts a comment in MySQL only (it is an operator in PostgreSQL).
            end = sql.find("\n", i)
            if end == -1:
                end = len(sql)
            out.append(" ")
            i = end
        elif sql.startswith("/*", i):
            if dialect in _MYSQL_DIALECTS and (sql.startswith("/*!", i) or sql.startswith("/*M!", i)):
                # MySQL (and MariaDB, for /*M!) runs the text inside as SQL.
                raise UnsafeQueryError("Comments that start with /*! are run as SQL by MySQL and are not allowed.")
            if dialect in _MYSQL_DIALECTS and sql.startswith("/*+", i):
                # e.g. /*+ MAX_EXECUTION_TIME(0) */ or /*+ SET_VAR(...) */ would undo the session's limits.
                raise UnsafeQueryError("Optimizer hints (/*+ ... */) are not allowed: they can lift the query timeout.")
            end = _comment_end(sql, i, nested=dialect == "postgresql")
            if end == -1:
                out.append(sql[i:])
                break
            out.append(" ")
            i = end + 2
        elif sql[i] in ("'", '"', "`"):
            end = _closing_quote(sql, i, backslash)
            if dialect == "postgresql" and sql[i] == "'" and end != _closing_quote(sql, i, backslash=True):
                # PostgreSQL takes \' as an escaped quote in E'...' strings (and in every
                # string when standard_conforming_strings is off) but not in plain ones.
                # Rather than guess which kind this is, refuse the one spelling they differ on.
                raise UnsafeQueryError(
                    "A backslash before a quote does not mean the same in every PostgreSQL string. "
                    "Write '' for a quote inside a string."
                )
            if end == -1:
                out.append(sql[i:])
                break
            if sql[i] == "'":
                # Blank out the string so keywords or ';' inside it don't trip the checks.
                out.append("''")
            else:
                # A name in double quotes or backticks is kept, so a keyword inside it is still refused.
                out.append(sql[i : end + 1])
            i = end + 1
        elif sql[i] == "$" and dialect == "postgresql" and _DOLLAR_QUOTE.match(sql, i):
            # $$ ... $$ and $tag$ ... $tag$ are strings in PostgreSQL, and a ' inside one is plain text.
            raise UnsafeQueryError("Dollar-quoted strings ($$...$$) are not allowed. Write the string in single quotes.")
        elif sql[i] == "[" and dialect == "sqlite":
            # [name] is a quoted name in SQLite. It has no escape: the first ] ends it.
            end = sql.find("]", i + 1)
            if end == -1:
                out.append(sql[i:])
                break
            out.append(sql[i : end + 1])
            i = end + 1
        else:
            out.append(sql[i])
            i += 1
    return "".join(out)


def check_read_only(sql: str, dialect: str = "sqlite") -> str:
    """Return the cleaned SQL if it is a single SELECT/WITH statement, else raise.

    ``dialect`` is the database the query will run on ("sqlite", "postgresql",
    "mysql" or "mariadb"), because they read quotes and comments differently.
    """
    if not sql or not sql.strip():
        raise UnsafeQueryError("Empty query.")
    cleaned = sql.strip().rstrip(";").strip()
    for scan in _readings(cleaned, dialect):
        if ";" in scan:
            raise UnsafeQueryError("Only one statement is allowed per query.")
        if not re.match(r"^\s*(select|with)\b", scan, re.IGNORECASE):
            raise UnsafeQueryError("Only SELECT (or WITH ... SELECT) queries are allowed.")
        match = _FORBIDDEN.search(scan)
        if match:
            word = (match.group(1) or match.group(0)).upper()
            raise UnsafeQueryError(f"Keyword '{' '.join(word.split())}' is not allowed.")
    return cleaned


def _readings(sql: str, dialect: str) -> list[str]:
    """The query with comments and strings stripped, once for each way the database may read it.

    MySQL reads ``\\'`` inside a string as an escaped quote, unless the server
    runs in NO_BACKSLASH_ESCAPES mode, where the backslash is an ordinary
    character and the quote ends the string. The checker cannot know the mode,
    so a MySQL query has to pass under both readings.
    """
    readings = [_strip_comments_and_literals(sql, dialect)]
    if dialect in _MYSQL_DIALECTS:
        readings.append(_strip_comments_and_literals(sql, dialect, backslash=True))
    return readings


@dataclass
class QueryResult:
    """The rows a query returned. ``truncated`` is True when the row cap cut some off."""

    columns: list[str]
    rows: list[tuple]
    truncated: bool
    elapsed_ms: float


class Database:
    """A read-only handle on a SQLite database file."""

    dialect = "sqlite"
    dialect_label = "SQLite"

    def __init__(self, path: str | Path, timeout_s: float = DEFAULT_TIMEOUT_S):
        path = Path(path).resolve()
        if not path.exists():
            raise FileNotFoundError(f"Database not found: {path}")
        self.path = path
        self.timeout_s = timeout_s
        # as_uri() escapes characters like '#', '?' and '%', which would otherwise
        # cut the file name short or be read as part of the URI options.
        self.conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, check_same_thread=False)
        self.conn.execute("PRAGMA query_only = ON")

    @property
    def label(self) -> str:
        return self.path.name

    def close(self) -> None:
        self.conn.close()

    # --- schema exploration -------------------------------------------------

    def list_tables(self) -> list[str]:
        """Names of all tables and views, sorted. SQLite's own sqlite_* tables are left out."""
        rows = self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table', 'view') "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        return [r[0] for r in rows]

    def _require_table(self, table: str) -> str:
        lookup = {t.lower(): t for t in self.list_tables()}
        if table.lower() not in lookup:
            raise ValueError(f"Unknown table '{table}'. Available: {', '.join(lookup.values())}")
        return lookup[table.lower()]

    def describe_table(self, table: str) -> str:
        """Columns, types, keys, foreign keys and row count for one table."""
        table = self._require_table(table)
        q = '"' + table.replace('"', '""') + '"'
        cols = self.conn.execute(f"PRAGMA table_info({q})").fetchall()
        fks = self.conn.execute(f"PRAGMA foreign_key_list({q})").fetchall()
        count = self.conn.execute(f"SELECT COUNT(*) FROM {q}").fetchone()[0]

        lines = [f"Table {table} ({count} rows)", "Columns:"]
        for _cid, name, ctype, notnull, _default, pk in cols:
            flags = []
            if pk:
                flags.append("PRIMARY KEY")
            if notnull:
                flags.append("NOT NULL")
            lines.append(f"  - {name} {ctype or ''} {' '.join(flags)}".rstrip())
        if fks:
            lines.append("Foreign keys:")
            for fk in fks:
                # (id, seq, table, from, to, on_update, on_delete, match)
                lines.append(f"  - {fk[3]} -> {fk[2]}.{fk[4]}")
        return "\n".join(lines)

    def column_names(self, table: str) -> list[str]:
        """The names of a table's columns, in the order they were declared."""
        table = self._require_table(table)
        q = '"' + table.replace('"', '""') + '"'
        return [row[1] for row in self.conn.execute(f"PRAGMA table_info({q})").fetchall()]

    def foreign_keys(self, table: str) -> list[tuple[str, str, str | None]]:
        """A table's foreign keys as (column, referenced table, referenced column).

        The referenced column is None when the key was declared without one
        (``REFERENCES customer``), which means the other table's primary key.
        """
        table = self._require_table(table)
        q = '"' + table.replace('"', '""') + '"'
        # (id, seq, table, from, to, on_update, on_delete, match)
        return [(fk[3], fk[2], fk[4]) for fk in self.conn.execute(f"PRAGMA foreign_key_list({q})").fetchall()]

    def sample_rows(self, table: str, limit: int = 3) -> QueryResult:
        """The first few rows of a table. ``limit`` is kept between 1 and 10."""
        table = self._require_table(table)
        limit = max(1, min(int(limit), 10))
        q = '"' + table.replace('"', '""') + '"'
        return self.run_query(f"SELECT * FROM {q} LIMIT {limit}")

    # --- query execution ----------------------------------------------------

    def run_query(self, sql: str, max_rows: int = DEFAULT_MAX_ROWS) -> QueryResult:
        """Run one read-only query and return at most ``max_rows`` rows.

        Raises UnsafeQueryError if the SQL is not a single SELECT/WITH statement
        and TimeoutError if it runs longer than ``timeout_s``. When there were
        more rows than ``max_rows``, the result has ``truncated`` set to True.
        """
        sql = check_read_only(sql)
        deadline = time.monotonic() + self.timeout_s
        # Called every N VM instructions; a non-zero return aborts the query.
        self.conn.set_progress_handler(lambda: int(time.monotonic() > deadline), 10_000)
        start = time.monotonic()
        try:
            cur = self.conn.execute(sql)
            rows = cur.fetchmany(max_rows + 1)
        except sqlite3.OperationalError as e:
            if "interrupted" in str(e):
                raise TimeoutError(f"Query exceeded {self.timeout_s:g}s timeout.") from e
            raise
        finally:
            self.conn.set_progress_handler(None, 0)
        elapsed = (time.monotonic() - start) * 1000
        columns = [d[0] for d in cur.description] if cur.description else []
        truncated = len(rows) > max_rows
        return QueryResult(columns, rows[:max_rows], truncated, elapsed)

    def explain(self, sql: str) -> str:
        """How SQLite would run a query (EXPLAIN QUERY PLAN), without running it.

        The query goes through the same check as ``run_query``, so only a
        single SELECT/WITH statement can be explained. "SCAN" means every row
        of a table is read; "SEARCH ... USING INDEX" means an index is used.
        """
        sql = check_read_only(sql)
        return format_plan(self.conn.execute(f"EXPLAIN QUERY PLAN {sql}").fetchall())


def format_plan(rows: list[tuple]) -> str:
    """SQLite's EXPLAIN QUERY PLAN rows as an indented tree.

    Each row is (id, parent id, unused, text). A step that belongs to another
    (the scan inside a subquery) is indented under it.
    """
    depth: dict[int, int] = {0: -1}  # 0 is the invisible root every top-level step hangs from
    lines = []
    for step_id, parent, _unused, detail in rows:
        depth[step_id] = depth.get(parent, -1) + 1
        lines.append("  " * depth[step_id] + str(detail))
    return "\n".join(lines)


def format_result(result: QueryResult, max_display: int = 50) -> str:
    """Render a result as a compact pipe-separated table for the model."""
    if not result.columns:
        return "(no columns)"
    shown = result.rows[:max_display]
    lines = [" | ".join(result.columns)]
    for row in shown:
        lines.append(" | ".join("NULL" if v is None else str(v) for v in row))
    total = f"{len(result.rows)}{'+' if result.truncated else ''}"
    footer = f"({total} rows"
    if len(result.rows) > len(shown) or result.truncated:
        footer += f", showing first {len(shown)}"
    footer += ")"
    lines.append(footer)
    return "\n".join(lines)
