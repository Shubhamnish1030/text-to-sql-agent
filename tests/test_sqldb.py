"""PostgreSQL / MySQL backend tests that need no server."""

import pytest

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
