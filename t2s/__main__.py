"""Command-line interface.

    python -m t2s "Which genre has the most tracks?"
    python -m t2s            # interactive mode
    python -m t2s --json "Which genre has the most tracks?"   # machine-readable
    python -m t2s --tables   # list the tables, without calling the model
    python -m t2s --describe Track   # one table's columns and keys, also without the model
    python -m t2s --sql "SELECT Name FROM Genre LIMIT 3"   # run your own read-only query
    python -m t2s --explain "SELECT * FROM Track WHERE TrackId = 5"   # the query plan, nothing is run
    python -m t2s --suggest-tables "Which artists have the most tracks?"   # where to look, by word matching
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from pathlib import Path

import anthropic
from sqlalchemy.exc import ArgumentError

from .agent import DEFAULT_MAX_TURNS, DEFAULT_MODEL, AgentResult, Step, TextToSQLAgent
from .cache import CachedDatabase
from .db import DEFAULT_MAX_ROWS, DEFAULT_TIMEOUT_S, QueryResult, UnsafeQueryError, format_result
from .history import append_history, format_entry, read_history
from .retrieval import suggest_tables
from .sqldb import open_database
from .tools import ToolError, execute_tool

DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "chinook.db"


def _print_step(step: Step) -> None:
    mark = "x" if step.is_error else ">"
    print(f"  {mark} {step.summary()}", file=sys.stderr)
    if step.is_error:
        print(f"    {step.output}", file=sys.stderr)


def _print_result(res: AgentResult) -> None:
    print(f"\n{res.answer}\n")
    if res.sql:
        print("SQL:")
        print("  " + "\n  ".join(res.sql.splitlines()))
    if res.result:
        print("\n" + format_result(res.result, max_display=20))
    print(
        f"\n[{res.turns} model calls, {len(res.steps)} tool calls, "
        f"{res.input_tokens} in / {res.output_tokens} out tokens]",
        file=sys.stderr,
    )


def _result_as_dict(res: AgentResult) -> dict:
    """The answer, SQL and result table as plain data for --json."""
    return {
        "question": res.question,
        "ok": res.ok,
        "answer": res.answer,
        "sql": res.sql,
        "columns": res.result.columns if res.result else None,
        "rows": [list(row) for row in res.result.rows] if res.result else None,
        "truncated": res.result.truncated if res.result else None,
        "model_calls": res.turns,
        "tool_calls": len(res.steps),
        "input_tokens": res.input_tokens,
        "output_tokens": res.output_tokens,
    }


def _rows_as_dict(sql: str, result: QueryResult) -> dict:
    """A query and its result as plain data, for --sql with --json."""
    return {
        "sql": sql,
        "columns": result.columns,
        "rows": [list(row) for row in result.rows],
        "truncated": result.truncated,
    }


def _write_csv(path: str, result: QueryResult) -> None:
    """Save a result as a CSV file with a header row. NULL becomes an empty cell."""
    # newline="" lets the csv module write the line ends itself, as its documentation asks.
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(result.columns)
        writer.writerows(result.rows)
    note = " (the row cap cut the result off; raise --max-rows for more)" if result.truncated else ""
    print(f"Wrote {len(result.rows)} rows to {path}{note}", file=sys.stderr)


def _print_json(res: AgentResult) -> None:
    # default=str covers values JSON has no type for (dates, decimals, bytes).
    print(json.dumps(_result_as_dict(res), indent=2, ensure_ascii=False, default=str))


def _positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        number = 0
    if number < 1:
        raise argparse.ArgumentTypeError(f"must be a whole number of at least 1, got {value!r}")
    return number


def _positive_seconds(value: str) -> float:
    try:
        seconds = float(value)
    except ValueError:
        seconds = 0.0
    # "not (seconds > 0)" also turns away nan; inf would mean no timeout at all
    if not (seconds > 0) or seconds == float("inf"):
        raise argparse.ArgumentTypeError(f"must be a number of seconds greater than 0, got {value!r}")
    return seconds


def open_or_exit(target: str, timeout_s: float = DEFAULT_TIMEOUT_S, schema: str | None = None):
    """Open the database, or end the program with a message that says what to do."""
    try:
        return open_database(target, timeout_s=timeout_s, schema=schema)
    except FileNotFoundError as e:
        hint = " Run `python scripts/download_chinook.py` to get the sample database." if target == str(DEFAULT_DB) else ""
        sys.exit(f"{e}.{hint}")
    except (ValueError, ArgumentError) as e:
        # an unsupported database type, or a URL SQLAlchemy cannot read
        sys.exit(f"Cannot open the database: {e}")
    except ImportError as e:
        # e.g. mysql://... asks for a driver that requirements.txt does not install
        sys.exit(
            f"Cannot open the database: {e}. Name an installed driver in the URL, "
            "like postgresql+psycopg://... or mysql+pymysql://..."
        )


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="t2s", description="Ask questions about a SQLite, PostgreSQL or MySQL database.")
    p.add_argument("question", nargs="*", help="Question to ask (omit for interactive mode).")
    p.add_argument(
        "--db",
        default=os.environ.get("T2S_DB", str(DEFAULT_DB)),
        help="SQLite file path, or a URL like postgresql+psycopg://user:pw@host/db or "
        "mysql+pymysql://user:pw@host/db (default: $T2S_DB or the Chinook demo).",
    )
    p.add_argument("--schema", default=None, help="Postgres schema / MySQL database to explore.")
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--effort", default="medium", choices=["low", "medium", "high", "xhigh", "max"])
    p.add_argument(
        "--max-rows",
        type=_positive_int,
        default=DEFAULT_MAX_ROWS,
        help=f"Most rows a query may return (default: {DEFAULT_MAX_ROWS}).",
    )
    p.add_argument(
        "--max-turns",
        type=_positive_int,
        default=DEFAULT_MAX_TURNS,
        help=f"Most model calls the agent may make for one question (default: {DEFAULT_MAX_TURNS}).",
    )
    p.add_argument(
        "--timeout",
        type=_positive_seconds,
        default=DEFAULT_TIMEOUT_S,
        metavar="SECONDS",
        help=f"Stop a query that runs longer than this (default: {DEFAULT_TIMEOUT_S:g}).",
    )
    p.add_argument(
        "--tables",
        action="store_true",
        help="List the tables and views in the database and exit (no API key needed).",
    )
    p.add_argument(
        "--describe",
        metavar="TABLE",
        help="Show one table's columns, keys and row count and exit (no API key needed).",
    )
    p.add_argument(
        "--sql",
        metavar="QUERY",
        help="Run one read-only query yourself and print the result, through the same "
        "checks as the agent's queries (no API key needed).",
    )
    p.add_argument(
        "--explain",
        metavar="QUERY",
        help="Show how the database would run a read-only query, without running it (no API key needed).",
    )
    p.add_argument(
        "--csv",
        metavar="FILE",
        help="Also save the result rows to FILE as CSV (with a single question or --sql).",
    )
    p.add_argument(
        "--history",
        metavar="FILE",
        default=os.environ.get("T2S_HISTORY"),
        help="Add every question, its answer and its SQL to FILE, one JSON object per line "
        "(default: $T2S_HISTORY, or no history).",
    )
    p.add_argument(
        "--show-history",
        type=_positive_int,
        metavar="N",
        help="Print the last N questions from the history file and exit.",
    )
    p.add_argument(
        "--suggest-tables",
        action="store_true",
        help="Show which tables the question is probably about, by matching its words to "
        "table and column names, and exit (no API key needed).",
    )
    p.add_argument(
        "--hint-tables",
        action="store_true",
        help="Send the model the tables --suggest-tables would show along with the question, "
        "so it knows where to start on a database with many tables.",
    )
    p.add_argument(
        "--cache",
        action="store_true",
        help="Reuse the result when the agent runs the same query again within a minute, "
        "as it does when it submits a query it has just tested.",
    )
    p.add_argument("--quiet", action="store_true", help="Don't print the agent's tool calls.")
    p.add_argument(
        "--json",
        action="store_true",
        help="Print the answer, SQL and result rows as JSON on stdout (tool calls still go to stderr).",
    )
    args = p.parse_args(argv)
    if args.csv and not args.question and args.sql is None:
        # In interactive mode every answer would overwrite the file of the one before.
        p.error("--csv needs a question or --sql")
    if args.show_history:
        if not args.history:
            p.error("--show-history needs --history FILE (or $T2S_HISTORY)")
        entries = read_history(args.history, last=args.show_history)
        print("\n".join(format_entry(e) for e in entries) if entries else f"No history in {args.history}.")
        return 0

    db = open_or_exit(args.db, timeout_s=args.timeout, schema=args.schema)

    if args.tables:
        # Only the database is read here, the model is never called.
        print("\n".join(db.list_tables()))
        return 0
    if args.describe:
        try:
            print(db.describe_table(args.describe))
        except ValueError as e:  # unknown table: the message lists the real ones
            sys.exit(str(e))
        return 0

    if args.sql is not None:
        if args.question:
            p.error("--sql runs a query as it is, so it cannot be combined with a question")
        try:
            _text, result = execute_tool(db, "run_query", {"sql": args.sql}, max_rows=args.max_rows)
        except ToolError as e:  # refused by the checker, timed out, or rejected by the database
            sys.exit(str(e))
        if args.json:
            print(json.dumps(_rows_as_dict(args.sql, result), indent=2, ensure_ascii=False, default=str))
        else:
            # Nobody is paying for these tokens, so every row up to the cap is shown.
            print(format_result(result, max_display=args.max_rows))
        if args.csv:
            _write_csv(args.csv, result)
        return 0

    if args.explain is not None:
        try:
            print(db.explain(args.explain))
        except (UnsafeQueryError, TimeoutError) as e:
            sys.exit(str(e))
        except Exception as e:  # the database's own error: a syntax mistake, an unknown table, ...
            sys.exit(f"{type(e).__name__}: {e}")
        return 0

    if args.suggest_tables:
        if not args.question:
            p.error("--suggest-tables needs a question")
        matched, joins = suggest_tables(db, " ".join(args.question))
        if not matched:
            print("No table or column name shares a word with the question.")
            return 0
        print(f"Tables that match the question: {', '.join(matched)}")
        if joins:
            print(f"Tables needed to join them: {', '.join(joins)}")
        return 0

    if args.cache:
        db = CachedDatabase(db)
    agent = TextToSQLAgent(
        db,
        model=args.model,
        effort=args.effort,
        max_turns=args.max_turns,
        max_rows=args.max_rows,
        hint_tables=args.hint_tables,
    )
    on_step = None if args.quiet else _print_step
    show = _print_json if args.json else _print_result

    def ask(q: str) -> bool:
        """Answer one question and print it. Returns False if the API call failed."""
        try:
            res = agent.ask(q, on_step=on_step)
            show(res)
            if args.csv and res.result:
                _write_csv(args.csv, res.result)
            if args.history:
                append_history(args.history, res, db.label)
            return True
        except anthropic.AuthenticationError:
            sys.exit("Authentication failed: check ANTHROPIC_API_KEY (see README).")
        except TypeError as e:
            if "authentication" not in str(e).lower():
                raise
            sys.exit("No API key found: export ANTHROPIC_API_KEY=... (see README).")
        except anthropic.APIError as e:
            print(f"API error: {e}", file=sys.stderr)
            return False

    if args.question:
        # A script that runs one question can tell from the exit status that it got no answer.
        return 0 if ask(" ".join(args.question)) else 1

    print(f"Connected to {db.label}. Ask a question (Ctrl-D to quit).", file=sys.stderr if args.json else sys.stdout)
    while True:
        try:
            q = input("\n? ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if q:
            ask(q)


if __name__ == "__main__":
    raise SystemExit(main())
