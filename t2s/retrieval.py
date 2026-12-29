"""Pick the tables a question is probably about, by matching words.

The agent explores a schema through tools, which works well for a handful of
tables. With hundreds, even the list of names is long, and it helps to know
where to look first. This module ranks tables by the words a question shares
with their names and columns. It uses the standard library only: no
embeddings, no model call, no index to build.
"""

from __future__ import annotations

import re
from collections import Counter, deque

# Words that say nothing about which table is meant.
STOPWORDS = frozenset(
    "a an and are as at be by did do does each every for from had has have how i in is it its "
    "list many me most much of on or per show than that the their them there these this those "
    "to was were what when where which who whose with".split()
)

# "InvoiceLine" -> Invoice, Line; "HTTPStatus" -> HTTP, Status; "address2" -> address, 2
_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")


def singular(word: str) -> str:
    """A rough singular of a lowercase English word: "countries" -> "country", "boxes" -> "box".

    It only has to treat the question and the schema the same way, so that
    "tracks" in a question meets a table called Track. It does not have to be
    right about English ("series" becomes "sery" on both sides).
    """
    if len(word) <= 3:
        return word
    if word.endswith("ies"):
        return word[:-3] + "y"
    if word.endswith("es") and word[:-2].endswith(("s", "x", "z", "ch", "sh")):
        return word[:-2]
    if word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def words(text: str) -> list[str]:
    """The meaningful words of a question or of a table or column name, lowercase and singular.

    Names are split where a person would split them: ``InvoiceLine``,
    ``invoice_line`` and ``invoice line`` all give ``["invoice", "line"]``.
    """
    found = [singular(match.group(0).lower()) for match in _WORD.finditer(text)]
    return [word for word in found if word not in STOPWORDS]


TABLE_NAME_WEIGHT = 3.0   # the question names the table itself
COLUMN_NAME_WEIGHT = 1.0  # the question names one of its columns


def score_tables(question: str, schema: dict[str, list[str]]) -> list[tuple[str, float]]:
    """Rank tables by the words they share with the question, best first.

    ``schema`` maps each table name to its column names. A table scores for
    the share of its own name the question mentions ("invoice" is all of
    Invoice but half of InvoiceLine) and, less, for each question word found in
    its column names. A column word counts for less the more tables have it:
    "name" is in half the schema and says little, "milliseconds" is in one
    table and says a lot. Tables that share nothing are left out, and ties are
    in alphabetical order so the result is the same on every run.
    """
    asked = set(words(question))
    name_words = {table: set(words(table)) for table in schema}
    # A word of the table's own name is not counted again for TrackId or track_name,
    # and "id" is in nearly every table, so it tells them apart no better than "the".
    column_words = {
        table: {word for column in columns for word in words(column)} - name_words[table] - {"id"}
        for table, columns in schema.items()
    }
    tables_with = Counter(word for found in column_words.values() for word in found)

    scored = []
    for table in schema:
        score = sum(COLUMN_NAME_WEIGHT / tables_with[word] for word in asked & column_words[table])
        if name_words[table]:
            score += TABLE_NAME_WEIGHT * len(asked & name_words[table]) / len(name_words[table])
        if score > 0:
            scored.append((table, score))
    return sorted(scored, key=lambda item: (-item[1], item[0].lower()))


def read_schema(db) -> dict[str, list[str]]:
    """Every table of ``db`` with its column names, in the shape ``score_tables`` takes."""
    return {table: db.column_names(table) for table in db.list_tables()}


def relevant_tables(db, question: str, limit: int = 5) -> list[str]:
    """The tables of ``db`` that ``question`` is most likely about, best first, at most ``limit``.

    The list is empty when the question shares no word with the schema. That
    is not proof that no table fits ("songs" are in Track), so callers should
    treat the result as a place to start and not as the only tables allowed.
    """
    ranked = score_tables(question, read_schema(db))
    return [table for table, _score in ranked[:limit]]


def read_links(db) -> dict[str, set[str]]:
    """Which tables are joined by a foreign key, in either direction."""
    tables = db.list_tables()
    real_name = {table.lower(): table for table in tables}
    links: dict[str, set[str]] = {table: set() for table in tables}
    for table in tables:
        for _column, other, _other_column in db.foreign_keys(table):
            other = real_name.get(other.lower())  # a key may spell the table's name in another case
            if other and other != table:
                links[table].add(other)
                links[other].add(table)
    return links


def _path_between(start: str, goal: str, links: dict[str, set[str]]) -> list[str] | None:
    """The shortest chain of linked tables from ``start`` to ``goal``, both included."""
    paths = deque([[start]])
    seen = {start}
    while paths:
        path = paths.popleft()
        if path[-1] == goal:
            return path
        for neighbour in sorted(links.get(path[-1], ())):  # sorted: the same path on every run
            if neighbour not in seen:
                seen.add(neighbour)
                paths.append(path + [neighbour])
    return None


def join_tables(tables: list[str], links: dict[str, set[str]], max_between: int = 2) -> list[str]:
    """The tables needed to join ``tables`` to each other that are not in the list yet.

    A question about artists and tracks names two tables, but the only way from
    Track to Artist is through Album. For every pair, the tables on the
    shortest foreign-key path between them are returned, unless that path has
    more than ``max_between`` tables in the middle.
    """
    extra: list[str] = []
    for i, first in enumerate(tables):
        for second in tables[i + 1 :]:
            path = _path_between(first, second, links)
            if path is None or len(path) - 2 > max_between:
                continue
            for table in path[1:-1]:
                if table not in tables and table not in extra:
                    extra.append(table)
    return extra


def suggest_tables(db, question: str, limit: int = 5) -> tuple[list[str], list[str]]:
    """Where to look for a question: (tables that match its words, tables needed to join those)."""
    matched = relevant_tables(db, question, limit=limit)
    joins = join_tables(matched, read_links(db)) if len(matched) > 1 else []
    return matched, joins


def table_hint(db, question: str, limit: int = 5) -> str:
    """One sentence for the model about where to start, or "" when nothing matches."""
    matched, joins = suggest_tables(db, question, limit=limit)
    if not matched:
        return ""
    hint = f"Hint from matching the question's words to the schema (a guess, it can be wrong or incomplete): start with {', '.join(matched)}"
    if joins:
        hint += f"; {', '.join(joins)} may be needed to join them"
    return hint + "."
