# Text-to-SQL Agent

Ask questions about a database in plain English, from the terminal, a web UI or **Slack**, or plug its read-only database tools into another AI client as an **MCP server**. Works with **PostgreSQL, MySQL/MariaDB and SQLite**. The agent explores the schema, writes SQL, runs it, fixes its own mistakes, and answers with both the result and the query it used.

```
$ python -m t2s "Which sales agent brought in the most revenue?"
  > list_tables
  > describe_table({"table": "Employee"})
  > describe_table({"table": "Customer"})
  > describe_table({"table": "Invoice"})
  > run_query: SELECT e.FirstName, e.LastName, ROUND(SUM(i.Total), 2) AS revenue FROM Employee e JOIN ...
  > final_answer: SELECT e.FirstName, e.LastName, ROUND(SUM(i.Total), 2) AS revenue FROM Employee e JOIN ...

Jane Peacock brought in the most revenue: $833.04 from the customers she supports.
```

Built with the [Claude API](https://docs.claude.com) tool use and a hand-written agent loop. Demo data is the [Chinook](https://github.com/lerocha/chinook-database) music-store database (11 tables: artists, albums, tracks, customers, invoices, ...).

## How it works

```
question ──► ┌──────────────────────── agent loop ────────────────────────┐
             │  model ──tool call──► list_tables / describe_table /      │
             │    ▲                  sample_rows / run_query              │
             │    └────result or error───────────┘                        │
             │  ...repeats until the model calls final_answer(sql, answer)│
             └────────────────────────────────────────────────────────────┘
                                   │
                    answer + SQL + full result table
```

1. **Explore.** The model doesn't get the whole schema up front. It lists tables and describes only the ones it needs, the same way a person would. This keeps context small and still works on large databases.
2. **Test.** It runs candidate queries with `run_query` and sees real results (capped at 50 rows).
3. **Self-correct.** SQL errors (unknown column, syntax) go back to the model as `is_error` tool results, and it fixes the query.
4. **Answer.** It calls `final_answer` with the SQL and a plain-language answer. The SQL runs once more, and if it fails, the model gets the error and tries again.

The loop is in [`t2s/agent.py`](t2s/agent.py) (~150 lines). It's written by hand rather than with an SDK helper so every step is visible.

## Safety

Model-written SQL is untrusted input, so independent layers guard it ([`t2s/db.py`](t2s/db.py), [`t2s/sqldb.py`](t2s/sqldb.py)):

| Layer | SQLite | PostgreSQL / MySQL |
|---|---|---|
| Database login | n/a | Use a login with **SELECT grants only** (setup below). This is the real guarantee. |
| Read-only session | `mode=ro` + `PRAGMA query_only` | `default_transaction_read_only = on` / `SET SESSION TRANSACTION READ ONLY` on every pooled connection. Writes fail even if the login has write grants (tested). |
| Query validator | Single `SELECT`/`WITH` only; rejects `DELETE`, `DROP`, `PRAGMA`, stacked `;` ... | Same, plus clauses that write files, lock rows or leave the DB inside a SELECT: `INTO OUTFILE`, `SELECT INTO`, `FOR UPDATE`, `pg_read_file`, `LOAD_FILE`, `dblink`, `set_config`, `nextval`, `pg_sleep` ... |
| Resource limits | 5 s timeout (progress handler), row cap | 5 s server-side `statement_timeout` / `max_execution_time`, row cap |

String literals and comments are stripped before validation, so `WHERE name = 'drop; it'` isn't a false positive.

The stripping follows the rules of the database the query runs on, because a validator that reads a quote or a comment differently from the server can be made to miss what the server runs:

| Database | What the validator takes into account |
|---|---|
| SQLite | `[name]` and `` `name` `` quote a name, so a `'` inside one does not open a string. |
| MySQL / MariaDB | `#` starts a comment, and `--` only does when a space follows. `\'` is an escaped quote or the end of the string depending on the server's SQL mode, so the query must pass both ways. `/*! ... */` (run as SQL) and `/*+ ... */` hints (can lift the timeout) are refused. |
| PostgreSQL | Block comments nest. Dollar-quoted strings (`$$...$$`) and a backslash right before a quote (`E'\''`) are refused, with a message that tells the model to write the string with `''` instead. |

These rules come from the databases' documentation and are covered by offline tests of the validator ([`tests/test_db.py`](tests/test_db.py)). The MySQL and PostgreSQL rules have not been run against live servers.

## Quick start

```bash
git clone https://github.com/Shubhamnish1030/text-to-sql-agent.git
cd text-to-sql-agent
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python scripts/download_chinook.py          # ~1 MB sample database

export ANTHROPIC_API_KEY=sk-ant-...          # https://console.anthropic.com
```

**CLI**

```bash
python -m t2s "Which 5 artists have the most albums?"
python -m t2s                                # interactive mode
python -m t2s --db path/to/your.db "..."     # any SQLite database
python -m t2s --effort low "..."             # cheaper/faster
python -m t2s --max-rows 50 "..."            # cap the rows a query returns (default 200)
python -m t2s --max-turns 8 "..."            # stop after 8 model calls (default 15)
python -m t2s --timeout 30 "..."             # let a slow query run for up to 30 seconds (default 5)
python -m t2s --cache "..."                  # don't re-run a query the agent has just tested
python -m t2s --json "..." > answer.json     # answer, SQL and rows as JSON, for scripts
python -m t2s --csv rows.csv "..."           # also save the result rows as a CSV file
python -m t2s --history asked.jsonl "..."    # keep a log of questions, answers and SQL (or set T2S_HISTORY)
python -m t2s --history asked.jsonl --show-history 5   # the last 5 logged questions
python -m t2s --tables                       # list the tables; no API key needed
python -m t2s --describe Album               # one table's columns and keys; no API key needed
python -m t2s --sql "SELECT ..."             # run your own read-only query; no API key needed
python -m t2s --explain "SELECT ..."         # the query plan, without running the query; no API key needed
python -m t2s --suggest-tables "..."         # which tables the question points to; no API key needed
python -m t2s --hint-tables "..."            # ask the question and send that suggestion with it
```

**Your own PostgreSQL / MySQL database**

```bash
python -m t2s --db "postgresql+psycopg://analyst:PASSWORD@host:5432/shop" "revenue by month this year"
python -m t2s --db "mysql+pymysql://analyst:PASSWORD@host:3306/shop" "top 10 customers by lifetime value"
export T2S_DB="postgresql+psycopg://..."     # or set it once for the CLI, web UI and Slack bot
```

Create a read-only login first:

```sql
-- PostgreSQL
CREATE ROLE analyst LOGIN PASSWORD '...';
GRANT CONNECT ON DATABASE shop TO analyst;
GRANT USAGE ON SCHEMA public TO analyst;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO analyst;
ALTER ROLE analyst SET default_transaction_read_only = on;

-- MySQL
CREATE USER 'analyst'@'%' IDENTIFIED BY '...';
GRANT SELECT ON shop.* TO 'analyst'@'%';
```

Point it at a read replica if there is one, so analytics questions never compete with production traffic.

**Demo Postgres in Docker**

```bash
python scripts/download_chinook.py --postgres
docker compose up -d
python -m t2s --db postgresql+psycopg://analyst:analyst@localhost:5433/chinook "top 5 genres by revenue"
```

**Slack bot**

Mention the bot in a channel or DM it. It replies in a thread with the answer, a result table and the SQL it ran.

```
@data which 3 countries have spent the most?

  The USA has spent the most ($523.06), then Canada ($303.96) and France ($195.10).
  country  total
  -------  ------
  USA      523.06
  Canada   303.96
  France   195.10
  SQL used: SELECT billing_country AS country, SUM(total) AS total FROM invoice ...
```

1. [api.slack.com/apps](https://api.slack.com/apps) → *Create New App* → *From a manifest* → paste [`slack_manifest.yml`](slack_manifest.yml).
2. Install it to the workspace (copy the `xoxb-` bot token), then under *Basic Information* create an app-level token with `connections:write` (`xapp-`).
3. Run it. Socket Mode means no public URL or open port is needed.

```bash
export SLACK_BOT_TOKEN=xoxb-... SLACK_APP_TOKEN=xapp-... ANTHROPIC_API_KEY=sk-ant-...
export T2S_DB="postgresql+psycopg://analyst:...@host/shop"
python -m t2s.slack_bot
```

**Web UI**

```bash
streamlit run app.py
```

Shows the agent's steps live, the answer, the SQL and the result table.

## Finding the right tables in a big schema

The agent explores through tools instead of reading the whole schema, but on a database with hundreds of tables even the list of names is long. [`t2s/retrieval.py`](t2s/retrieval.py) narrows it down with plain word matching, with no embeddings, no model call and no index to build:

```
$ python -m t2s --suggest-tables "playlists and artists"
Tables that match the question: Artist, Playlist, PlaylistTrack, Album
Tables needed to join them: Track
```

1. The question and every table and column name are split into lowercase singular words, so `InvoiceLine`, `invoice_line` and "invoice lines" all become `invoice`, `line`.
2. A table scores 3 points for the share of its own name the question mentions, and each question word found in its column names adds one point divided by the number of tables that have that word. A `Name` column, which is everywhere, says little; `Milliseconds` says a lot.
3. For every pair of matching tables, the tables on the shortest foreign-key path between them are added (at most two in between). That is how `Track` appears above, although the question never mentions it.

`--hint-tables` (or `TextToSQLAgent(db, hint_tables=True)`) sends this suggestion to the model as one extra sentence after the question. It is off by default. The MCP server offers the same thing as the `find_tables` tool.

Word matching has clear limits: "songs" does not find `Track`, and "revenue" does not find `Invoice.Total`. The suggestion is worded as a guess, and the model can still call `list_tables`. Whether the hint improves accuracy or cost has not been measured, because the eval has not been run against the live API with it.

## Use it as an MCP server

The same read-only tools can be handed to another AI client through the [Model Context Protocol](https://modelcontextprotocol.io). The client's own model then explores the schema and runs queries, and no Anthropic API key is needed on this side.

```bash
python -m t2s.mcp_server                                  # the Chinook demo database
python -m t2s.mcp_server --db path/to/your.db             # any SQLite database
python -m t2s.mcp_server --db "postgresql+psycopg://analyst:PASSWORD@host:5432/shop"
python -m t2s.mcp_server --max-rows 50 --timeout 30       # same limits as the CLI
```

A client starts the program itself and talks to it over stdin/stdout. For clients that read an `mcpServers` block (Claude Desktop's `claude_desktop_config.json`, a project's `.mcp.json`), the entry looks like this, with your own paths:

```json
{
  "mcpServers": {
    "t2s": {
      "command": "/path/to/text-to-sql-agent/.venv/bin/python",
      "args": ["-m", "t2s.mcp_server", "--db", "/path/to/text-to-sql-agent/data/chinook.db"],
      "env": {"PYTHONPATH": "/path/to/text-to-sql-agent"}
    }
  }
}
```

| Tool | What it does |
|---|---|
| `list_tables` | Names of all tables and views. |
| `find_tables` | A guess at which tables a question is about, from matching its words to table and column names. Only offered over MCP. |
| `describe_table` | Columns, types, keys, foreign keys and row count of one table. |
| `sample_rows` | A few example rows (`limit` 1-10, default 3). |
| `run_query` | One read-only `SELECT`, as a text table and as structured rows. |
| `explain_query` | The query plan of a `SELECT`, without running it. Only offered over MCP. |

Every query goes through the same validator, read-only connection, timeout and row cap as the agent's own queries (see [Safety](#safety)). A refused or failing query comes back as a tool result with `isError` set, so the client's model can read the message and fix its SQL. `final_answer` is not offered, because it only exists to end the agent's own loop.

The server ([`t2s/mcp_server.py`](t2s/mcp_server.py)) is JSON-RPC written by hand on the standard library: `initialize`, `ping`, `tools/list` and `tools/call` over the stdio transport, protocol revisions 2024-11-05 to 2025-06-18. The tests drive it line by line and as a real subprocess over pipes. [`scripts/check_mcp_client.py`](scripts/check_mcp_client.py) goes one step further and drives the server with the official MCP Python client library (`pip install mcp`, tried with version 2.4.1): it starts the server, lists the tools, calls each one, and checks that a `DELETE` is refused. It has not been tried with Claude Desktop or another desktop client yet.

## Use it from Python

The CLI, the web UI and the Slack bot are thin layers over two objects, which you can use in your own code:

```python
from t2s import TextToSQLAgent, open_database

db = open_database("data/chinook.db")     # or a postgresql+psycopg://... / mysql+pymysql://... URL
agent = TextToSQLAgent(db, effort="low")  # reads ANTHROPIC_API_KEY from the environment

res = agent.ask("Which genre has the most tracks?")
print(res.answer)           # the plain-language answer
print(res.sql)              # the query it used
print(res.result.columns)   # column names
print(res.result.rows)      # a list of tuples
print(res.ok, res.turns, len(res.steps))   # did it finish, model calls, tool calls
db.close()
```

`res.ok` is `False` when the model refused, stopped with no answer text (or with its text cut off), or used up its turns without calling `final_answer`. Pass `on_step=` to `ask` to see each tool call as it happens (`step.summary()` gives the one-line text the CLI prints).

The database object works on its own, with no API key. This is the same read-only access the agent's tools use:

```python
>>> from t2s import open_database
>>> db = open_database("data/chinook.db")
>>> db.list_tables()[:4]
['Album', 'Artist', 'Customer', 'Employee']
>>> db.run_query("SELECT Name FROM Genre ORDER BY Name LIMIT 3").rows
[('Alternative',), ('Alternative & Punk',), ('Blues',)]
>>> db.run_query("DELETE FROM Genre")
Traceback (most recent call last):
  ...
t2s.db.UnsafeQueryError: Only SELECT (or WITH ... SELECT) queries are allowed.
```

## Evaluation

[`evals/questions.json`](evals/questions.json) has 29 questions (easy / medium / hard), each with a reference SQL query. The eval measures **execution accuracy**: does the agent's query return the same data as the reference query? Comparing SQL text would be wrong, because many different queries are equivalent.

The comparison ([`t2s/compare.py`](t2s/compare.py)) ignores row order, rounds floats, and allows extra columns (e.g. the agent returns `genre, track_count` when only `genre` was asked for).

```bash
python evals/run_eval.py              # all 29 questions (real API calls)
python evals/run_eval.py --limit 5
python evals/run_eval.py --level hard # only one level: easy, medium or hard
python evals/run_eval.py --effort low # compare settings
python evals/run_eval.py --output run.json   # choose the results file
python evals/run_eval.py --check      # only run the reference queries; no API key needed
```

`--check` is for editing the question file: it runs every reference query and flags the ones that fail, return no rows or hit the row cap, without calling the model.

Results are saved to `evals/results/` with per-question SQL, answers, tool-call counts and token usage, so you can compare models and effort levels.

## Tests

```bash
pytest
```

No API key needed: the safety guard (allowed vs blocked queries, read-only enforcement, timeout, row cap), the result comparison, Slack message rendering, the agent loop driven by a scripted fake client (error recovery, blocked writes, turn limit, refusal handling, request shape), and the MCP server (every request type, and a full session with the server running as a subprocess).

PostgreSQL / MySQL tests run against real servers when given a URL with a **write-capable** user, to prove the session-level read-only mode blocks writes on its own (CI runs both):

```bash
T2S_TEST_PG_URL=postgresql+psycopg://rw:rw@localhost:5433/chinook \
T2S_TEST_MYSQL_URL=mysql+pymysql://rw:rw@localhost:3306/Chinook pytest
```

## Troubleshooting

**`No API key found: export ANTHROPIC_API_KEY=...`**
The key is not set in this terminal. Run `export ANTHROPIC_API_KEY=sk-ant-...` and try again; it has to be set again in every new terminal unless you add it to your shell profile. `Authentication failed` means a key is set but the API rejected it, so check it for a typo or a revoked key.

**`Database not found: .../data/chinook.db`**
The sample database is not in the repository. Run `python scripts/download_chinook.py` once to download it. If the path in the message is not the sample database, check `--db` and the `T2S_DB` environment variable, which takes the place of the default when it is set.

**`Cannot open the database: ...`**
The value of `--db` (or `T2S_DB`) has `://` in it, so it was read as a database URL, but it could not be used. `Unsupported database 'oracle'` means the URL is for a database other than PostgreSQL, MySQL or MariaDB. `No module named 'MySQLdb'` means the URL does not name a driver that is installed: write `mysql+pymysql://...` or `postgresql+psycopg://...`, as in the examples above.

**`Only SELECT (or WITH ... SELECT) queries are allowed.`**
The agent is read-only on purpose, so a question that asks it to change data ("delete the old invoices") cannot work. In the step log the refused query shows up as a line starting with `x`:

```
  x run_query: DELETE FROM Invoice WHERE InvoiceDate < '2022-01-01'
    Error: Only SELECT (or WITH ... SELECT) queries are allowed.
```

The model sees the same error and usually answers with a `SELECT` that shows the rows instead. `Keyword '...' is not allowed.` is the same guard catching a write or a risky function inside a `SELECT`, and `Only one statement is allowed per query.` means the query had a second statement after a `;`.

**The result stops at 200 rows**
That is the row cap, and a count like `200+ rows` means there were more. Raise it with `--max-rows`, or ask a narrower question.

## Project layout

```
t2s/
  agent.py      agent loop, system prompt
  tools.py      tool schemas + dispatch
  db.py         SQLite access, SQL guard, limits
  sqldb.py      PostgreSQL / MySQL access (SQLAlchemy), same interface
  slack_bot.py  Slack bot (Socket Mode)
  mcp_server.py MCP server (stdio), same tools for other clients
  retrieval.py  picks a question's tables by word matching
  cache.py      reuses the results of repeated queries
  history.py    log of asked questions (JSON Lines)
  compare.py    execution-accuracy result matching
  __main__.py   CLI
app.py          Streamlit UI
docker-compose.yml  demo Postgres with Chinook + read-only login
slack_manifest.yml  one-paste Slack app setup
evals/          questions + eval runner
tests/          offline unit tests
```

## Design choices

- **Tools instead of pasting the schema.** Pasting the whole schema into the prompt works for 11 tables but not for 500. Exploring through tools scales and mirrors how analysts work.
- **`final_answer` tool instead of parsing text.** The final SQL comes back as a structured field, so it can be re-run, shown and evaluated reliably. `strict: true` on every tool guarantees schema-valid arguments.
- **Errors are data.** Tool failures go back to the model (`is_error: true`) instead of crashing the loop, which is what makes self-correction possible.
- **Result caching is opt-in.** The agent usually tests a query and then submits the same SQL, which runs it twice. `--cache` (or wrapping the handle in `CachedDatabase`) reuses a result for up to a minute. It is off by default, because a cached answer can be up to a minute behind a live database.
- **Prompt caching.** Each turn re-sends a growing prefix (tools + system + history), so caching cuts the cost of multi-step questions.

## Roadmap

- [x] MySQL / PostgreSQL support (read-only user + read-only session)
- [x] Slack bot
- [ ] Business glossary (e.g. "active customer" = ordered in last 90 days) injected into the prompt
- [x] Schema retrieval by word matching, for databases with many tables
- [ ] Schema retrieval with embeddings, so that "songs" finds `Track`
- [ ] Larger benchmark (Spider / BIRD dev subset)
- [ ] Charts for numeric results
- [x] MCP server, so other MCP clients can use the database tools (checked with the official MCP Python client, not yet with a desktop client)

## License

MIT
