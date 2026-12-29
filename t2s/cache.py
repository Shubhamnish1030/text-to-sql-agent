"""Remember the results of recent queries, so the same SQL is not run twice.

The agent tests a query with ``run_query`` and then usually submits the very
same SQL with ``final_answer``, which runs it again. On a slow warehouse query
that second run is the price of the first one paid twice.
"""

from __future__ import annotations

from collections import OrderedDict

from .db import DEFAULT_MAX_ROWS, QueryResult


class CachedDatabase:
    """Wraps a database handle and answers repeated queries from memory.

    Everything but ``run_query`` (``list_tables``, ``describe_table``,
    ``label``, ...) is passed straight to the wrapped handle. At most
    ``max_entries`` results are kept; when one more arrives, the one that has
    gone unused the longest is dropped. Queries that fail are not remembered.
    """

    def __init__(self, db, max_entries: int = 64):
        if max_entries < 1:
            raise ValueError("max_entries must be at least 1")
        self.db = db
        self.max_entries = max_entries
        self.hits = 0
        self.misses = 0
        self._results: OrderedDict[tuple[str, int], QueryResult] = OrderedDict()

    def __getattr__(self, name: str):
        # Only called for names this class does not define itself.
        return getattr(self.db, name)

    def run_query(self, sql: str, max_rows: int = DEFAULT_MAX_ROWS) -> QueryResult:
        """Like the wrapped ``run_query``, but a repeated query returns the result it got before."""
        # Only the ends are trimmed: spaces inside the query may be inside a string.
        # The row cap is part of the key, because a result cut at 10 rows is not the answer for 200.
        key = (sql.strip(), max_rows)
        if key in self._results:
            self.hits += 1
            self._results.move_to_end(key)
            return self._results[key]
        self.misses += 1
        result = self.db.run_query(sql, max_rows=max_rows)
        self._results[key] = result
        if len(self._results) > self.max_entries:
            self._results.popitem(last=False)
        return result

    def clear(self) -> None:
        """Forget every remembered result."""
        self._results.clear()
