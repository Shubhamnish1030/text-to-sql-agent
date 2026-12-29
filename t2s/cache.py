"""Remember the results of recent queries, so the same SQL is not run twice.

The agent tests a query with ``run_query`` and then usually submits the very
same SQL with ``final_answer``, which runs it again. On a slow warehouse query
that second run is the price of the first one paid twice.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from typing import Callable

from .db import DEFAULT_MAX_ROWS, QueryResult


class CachedDatabase:
    """Wraps a database handle and answers repeated queries from memory.

    Everything but ``run_query`` (``list_tables``, ``describe_table``,
    ``label``, ...) is passed straight to the wrapped handle. At most
    ``max_entries`` results are kept; when one more arrives, the one that has
    gone unused the longest is dropped. Queries that fail are not remembered.

    The database may change while results sit in memory, so a result is only
    reused for ``max_age_s`` seconds after it was fetched (None: for as long
    as it is kept). ``clock`` is there for the tests.
    """

    def __init__(
        self,
        db,
        max_entries: int = 64,
        max_age_s: float | None = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        if max_entries < 1:
            raise ValueError("max_entries must be at least 1")
        if max_age_s is not None and max_age_s <= 0:
            raise ValueError("max_age_s must be greater than 0, or None")
        self.db = db
        self.max_entries = max_entries
        self.max_age_s = max_age_s
        self._clock = clock
        self.hits = 0
        self.misses = 0
        self._results: OrderedDict[tuple[str, int], tuple[float, QueryResult]] = OrderedDict()  # key -> (fetched at, result)

    def __getattr__(self, name: str):
        # Only called for names this class does not define itself.
        return getattr(self.db, name)

    def run_query(self, sql: str, max_rows: int = DEFAULT_MAX_ROWS) -> QueryResult:
        """Like the wrapped ``run_query``, but a repeated query returns the result it got before."""
        # Only the ends are trimmed: spaces inside the query may be inside a string.
        # The row cap is part of the key, because a result cut at 10 rows is not the answer for 200.
        key = (sql.strip(), max_rows)
        now = self._clock()
        if key in self._results:
            fetched_at, result = self._results[key]
            if self.max_age_s is None or now - fetched_at < self.max_age_s:
                self.hits += 1
                self._results.move_to_end(key)
                return result
            del self._results[key]  # too old: run it again below
        self.misses += 1
        result = self.db.run_query(sql, max_rows=max_rows)
        self._results[key] = (now, result)
        if len(self._results) > self.max_entries:
            self._results.popitem(last=False)
        return result

    def clear(self) -> None:
        """Forget every remembered result."""
        self._results.clear()
