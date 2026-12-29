"""Schema-exploration tests on a small database built for the test.

Chinook has only plain table names and no views, so these cases need their own file.
"""

import sqlite3

import pytest

from t2s import Database


@pytest.fixture
def shop(tmp_path):
    path = tmp_path / "shop.db"
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE customer (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
        CREATE TABLE "order items" (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            customer_id INTEGER REFERENCES customer(id),
            "unit price" REAL
        );
        CREATE VIEW big_spenders AS SELECT customer_id FROM "order items" WHERE "unit price" > 100;
        INSERT INTO customer VALUES (1, 'Asha'), (2, 'Ben');
    """)
    for n in range(15):
        conn.execute('INSERT INTO "order items" (customer_id, "unit price") VALUES (?, ?)', (1 + n % 2, n * 10.0))
    conn.commit()
    conn.close()

    database = Database(path)
    yield database
    database.close()


def test_views_are_listed_and_sqlite_tables_are_hidden(shop):
    # AUTOINCREMENT makes SQLite create its own sqlite_sequence table
    assert shop.list_tables() == ["big_spenders", "customer", "order items"]


def test_describe_a_table_whose_name_has_a_space(shop):
    assert shop.describe_table("Order Items").splitlines() == [
        "Table order items (15 rows)",
        "Columns:",
        "  - id INTEGER PRIMARY KEY",
        "  - customer_id INTEGER",
        "  - unit price REAL",
        "Foreign keys:",
        "  - customer_id -> customer.id",
    ]


def test_describe_a_view(shop):
    assert shop.describe_table("big_spenders").splitlines() == [
        "Table big_spenders (4 rows)",
        "Columns:",
        "  - customer_id INTEGER",
    ]


def test_sample_a_table_whose_name_has_a_space(shop):
    result = shop.sample_rows("order items", 2)
    assert result.columns == ["id", "customer_id", "unit price"]
    assert result.rows == [(1, 1, 0.0), (2, 2, 10.0)]


@pytest.mark.parametrize("asked, got", [(0, 1), (-5, 1), (3, 3), (10, 10), (500, 10), ("4", 4)])
def test_sample_rows_keeps_the_limit_between_1_and_10(shop, asked, got):
    assert len(shop.sample_rows("order items", asked).rows) == got


def test_sample_rows_on_an_unknown_table_lists_the_real_ones(shop):
    with pytest.raises(ValueError, match="Unknown table 'orders'. Available: big_spenders, customer, order items"):
        shop.sample_rows("orders")


def test_a_missing_file_is_not_created(tmp_path):
    missing = tmp_path / "nope.db"
    with pytest.raises(FileNotFoundError, match="Database not found"):
        Database(missing)
    assert not missing.exists()


def test_column_names_are_in_declared_order(shop):
    assert shop.column_names("customer") == ["id", "name"]
    assert shop.column_names("ORDER ITEMS") == ["id", "customer_id", "unit price"]  # case-insensitive, like describe
    assert shop.column_names("big_spenders") == ["customer_id"]  # a view has columns too


def test_column_names_of_an_unknown_table_is_an_error(shop):
    with pytest.raises(ValueError, match="Unknown table 'orders'. Available: big_spenders, customer, order items"):
        shop.column_names("orders")


def test_foreign_keys_name_the_column_and_what_it_points_to(shop):
    assert shop.foreign_keys("order items") == [("customer_id", "customer", "id")]
    assert shop.foreign_keys("customer") == []
    assert shop.foreign_keys("big_spenders") == []  # a view has none of its own


def test_a_foreign_key_declared_without_a_column_has_none(tmp_path):
    path = tmp_path / "notes.db"
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE author (id INTEGER PRIMARY KEY);
        CREATE TABLE note (id INTEGER PRIMARY KEY, author_id INTEGER REFERENCES author);
    """)
    conn.close()
    database = Database(path)
    try:
        assert database.foreign_keys("note") == [("author_id", "author", None)]
    finally:
        database.close()


def test_chinook_foreign_keys(db):
    assert sorted(db.foreign_keys("Track")) == [
        ("AlbumId", "Album", "AlbumId"),
        ("GenreId", "Genre", "GenreId"),
        ("MediaTypeId", "MediaType", "MediaTypeId"),
    ]
    assert sorted(ref for _col, ref, _to in db.foreign_keys("PlaylistTrack")) == ["Playlist", "Track"]
