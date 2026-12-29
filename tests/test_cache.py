"""Tests for the query result cache."""

import pytest

from t2s.cache import CachedDatabase
from t2s.db import QueryResult, UnsafeQueryError


class CountingDatabase:
    """A stand-in database that counts how often each query really runs."""

    label = "fake.db"
    dialect_label = "SQLite"

    def __init__(self):
        self.ran = []

    def run_query(self, sql, max_rows=200):
        self.ran.append((sql, max_rows))
        if "boom" in sql:
            raise UnsafeQueryError("Only SELECT (or WITH ... SELECT) queries are allowed.")
        return QueryResult(["n"], [(len(self.ran),)], False, 1.0)

    def list_tables(self):
        return ["a", "b"]


@pytest.fixture
def inner():
    return CountingDatabase()


def test_a_repeated_query_runs_once(inner):
    cached = CachedDatabase(inner)
    first = cached.run_query("SELECT 1")
    second = cached.run_query("SELECT 1")
    assert first is second and inner.ran == [("SELECT 1", 200)]
    assert (cached.hits, cached.misses) == (1, 1)


def test_different_queries_and_row_caps_are_kept_apart(inner):
    cached = CachedDatabase(inner)
    cached.run_query("SELECT 1")
    cached.run_query("SELECT 2")
    cached.run_query("SELECT 1", max_rows=10)
    assert len(inner.ran) == 3 and cached.hits == 0


def test_spaces_around_a_query_do_not_matter_but_spaces_inside_do(inner):
    cached = CachedDatabase(inner)
    cached.run_query("SELECT 'a b'")
    cached.run_query("  SELECT 'a b'\n")
    assert len(inner.ran) == 1
    cached.run_query("SELECT 'a  b'")  # a different string, so a different query
    assert len(inner.ran) == 2


def test_a_failed_query_is_not_remembered(inner):
    cached = CachedDatabase(inner)
    for _ in range(2):
        with pytest.raises(UnsafeQueryError):
            cached.run_query("boom")
    assert len(inner.ran) == 2 and cached.hits == 0


def test_the_result_unused_for_longest_is_dropped_when_the_cache_is_full(inner):
    cached = CachedDatabase(inner, max_entries=2)
    cached.run_query("SELECT 1")
    cached.run_query("SELECT 2")
    cached.run_query("SELECT 1")      # used again, so SELECT 2 is now the oldest
    cached.run_query("SELECT 3")      # pushes SELECT 2 out
    ran_before = len(inner.ran)
    cached.run_query("SELECT 1")
    cached.run_query("SELECT 3")
    assert len(inner.ran) == ran_before
    cached.run_query("SELECT 2")
    assert len(inner.ran) == ran_before + 1


def test_clear_forgets_everything(inner):
    cached = CachedDatabase(inner)
    cached.run_query("SELECT 1")
    cached.clear()
    cached.run_query("SELECT 1")
    assert len(inner.ran) == 2


def test_everything_else_is_passed_to_the_wrapped_database(inner):
    cached = CachedDatabase(inner)
    assert cached.label == "fake.db" and cached.dialect_label == "SQLite"
    assert cached.list_tables() == ["a", "b"]
    with pytest.raises(AttributeError):
        cached.no_such_thing


def test_max_entries_must_be_positive(inner):
    with pytest.raises(ValueError, match="max_entries must be at least 1"):
        CachedDatabase(inner, max_entries=0)


def test_it_wraps_the_real_sqlite_backend(db):
    cached = CachedDatabase(db)
    sql = "SELECT COUNT(*) FROM Genre"
    assert cached.run_query(sql).rows == [(25,)]
    assert cached.run_query(sql).rows == [(25,)]
    assert (cached.hits, cached.misses) == (1, 1)
    with pytest.raises(UnsafeQueryError):
        cached.run_query("DELETE FROM Genre")  # the safety check still applies
    assert "GenreId" in cached.describe_table("Genre")


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_a_result_is_reused_only_while_it_is_fresh(inner):
    clock = FakeClock()
    cached = CachedDatabase(inner, max_age_s=30, clock=clock)
    cached.run_query("SELECT 1")
    clock.now += 29
    cached.run_query("SELECT 1")
    assert len(inner.ran) == 1
    clock.now += 1  # 30 seconds after it was fetched
    cached.run_query("SELECT 1")
    assert len(inner.ran) == 2 and (cached.hits, cached.misses) == (1, 2)


def test_using_a_result_does_not_make_it_younger(inner):
    clock = FakeClock()
    cached = CachedDatabase(inner, max_age_s=30, clock=clock)
    cached.run_query("SELECT 1")
    for _ in range(3):
        clock.now += 10
        cached.run_query("SELECT 1")
    # asked every 10 seconds, but the data is from second 0, so at second 30 it is fetched again
    assert len(inner.ran) == 2


def test_a_rerun_result_is_fresh_again(inner):
    clock = FakeClock()
    cached = CachedDatabase(inner, max_age_s=30, clock=clock)
    cached.run_query("SELECT 1")
    clock.now += 40
    assert cached.run_query("SELECT 1").rows == [(2,)]  # the stand-in returns how many queries have run
    clock.now += 20
    assert cached.run_query("SELECT 1").rows == [(2,)]
    assert len(inner.ran) == 2


def test_without_a_maximum_age_results_never_go_stale(inner):
    clock = FakeClock()
    cached = CachedDatabase(inner, max_age_s=None, clock=clock)
    cached.run_query("SELECT 1")
    clock.now += 10_000_000
    cached.run_query("SELECT 1")
    assert len(inner.ran) == 1


@pytest.mark.parametrize("age", [0, -5])
def test_max_age_must_be_positive(inner, age):
    with pytest.raises(ValueError, match="max_age_s must be greater than 0, or None"):
        CachedDatabase(inner, max_age_s=age)
