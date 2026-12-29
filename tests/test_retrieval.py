"""Schema retrieval tests -- plain word matching, nothing to download or call."""

import pytest

from t2s.retrieval import join_tables, read_links, read_schema, relevant_tables, score_tables, singular, words


@pytest.mark.parametrize("name, expected", [
    ("InvoiceLine", ["invoice", "line"]),
    ("invoice_line", ["invoice", "line"]),
    ("invoice line", ["invoice", "line"]),
    ("INVOICE_LINE", ["invoice", "line"]),
    ("MediaTypeId", ["media", "type", "id"]),
    ("HTTPStatusCode", ["http", "status", "code"]),
    ("address2", ["address", "2"]),
    ("BillingPostalCode", ["billing", "postal", "code"]),
    ("order items", ["order", "item"]),
])
def test_names_are_split_into_words(name, expected):
    assert words(name) == expected


def test_a_question_loses_its_filler_words():
    assert words("Which 5 artists have the most albums?") == ["5", "artist", "album"]
    assert words("How many customers are there in each country?") == ["customer", "country"]
    assert words("What is the total of all invoices, per billing country") == ["total", "all", "invoice", "billing", "country"]


def test_text_without_words_gives_an_empty_list():
    assert words("") == [] and words("?!  --") == [] and words("the of and") == []


@pytest.mark.parametrize("plural, expected", [
    ("tracks", "track"),
    ("countries", "country"),
    ("addresses", "address"),
    ("boxes", "box"),
    ("invoices", "invoice"),
    ("genres", "genre"),
    ("matches", "match"),
    # left alone: already singular, or too short to tell
    ("address", "address"),
    ("status", "status"),
    ("analysis", "analysis"),
    ("bus", "bus"),
    ("track", "track"),
])
def test_singular(plural, expected):
    assert singular(plural) == expected


def test_singular_and_plural_forms_of_a_name_meet():
    assert words("employees") == words("Employee") == ["employee"]
    assert words("playlists tracks") == words("PlaylistTrack")


SHOP = {
    "customers": ["id", "name", "country", "signup_date"],
    "orders": ["id", "customer_id", "order_date", "total"],
    "order_items": ["id", "order_id", "product_id", "quantity", "unit_price"],
    "products": ["id", "name", "category", "price"],
    "audit_log": ["id", "happened_at", "actor", "action"],
}


def test_a_table_named_in_the_question_comes_first():
    assert score_tables("How many customers signed up?", SHOP)[0] == ("customers", 3.0)
    assert [t for t, _ in score_tables("list the products", SHOP)] == ["products", "order_items"]


def test_a_column_named_in_the_question_counts_for_less_than_a_table_name():
    ranked = dict(score_tables("total per country", SHOP))
    assert ranked == {"customers": 1.0, "orders": 1.0}
    ranked = dict(score_tables("orders by country", SHOP))
    # orders is named; customers only has the column; order_items is half named
    assert ranked == {"orders": 3.0, "order_items": 1.5, "customers": 1.0}


def test_a_table_scores_for_the_share_of_its_name_that_is_mentioned():
    ranked = score_tables("quantity of order items", SHOP)
    assert ranked[0] == ("order_items", 4.0)  # the whole name, plus the quantity column
    assert ("orders", 3.0) in ranked


def test_tables_that_share_no_word_are_left_out():
    assert score_tables("what is the weather like today?", SHOP) == []
    assert score_tables("", SHOP) == []
    assert "audit_log" not in dict(score_tables("customers and their orders", SHOP))


def test_id_columns_do_not_make_every_table_match():
    assert score_tables("show me the id", SHOP) == []


def test_ties_come_out_in_alphabetical_order():
    schema = {"zebra": ["name"], "Apple": ["name"], "mango": ["name"]}
    ranked = score_tables("name", schema)
    assert [table for table, _ in ranked] == ["Apple", "mango", "zebra"]
    assert len({score for _, score in ranked}) == 1


def test_a_column_word_counts_for_less_the_more_tables_have_it():
    schema = {
        "artist": ["id", "name"],
        "genre": ["id", "name"],
        "label": ["id", "name", "country"],
        "track": ["id", "name", "milliseconds"],
    }
    ranked = dict(score_tables("name and milliseconds", schema))
    assert ranked["artist"] == ranked["genre"] == ranked["label"] == pytest.approx(0.25)  # "name" is in all four
    assert ranked["track"] == pytest.approx(1.25)                                         # "milliseconds" only here
    # a word of the table's own name is not a column word, so it does not dilute the others
    assert dict(score_tables("country", schema)) == {"label": 1.0}


def test_singular_and_plural_do_not_matter():
    assert score_tables("customer", SHOP)[0][0] == "customers"
    assert score_tables("ORDER ITEMS", SHOP)[0][0] == "order_items"


def test_read_schema_lists_every_table_with_its_columns(db):
    schema = read_schema(db)
    assert sorted(schema) == sorted(db.list_tables()) and len(schema) == 11
    assert schema["Genre"] == ["GenreId", "Name"]
    assert schema["PlaylistTrack"] == ["PlaylistId", "TrackId"]


@pytest.mark.parametrize("question, expected_first", [
    ("How many customers are there?", ["Customer"]),
    ("List all media types.", ["MediaType"]),
    ("How many invoices were issued in 2022?", ["Invoice"]),
    ("How many tracks does the album 'Let There Be Rock' have?", ["Track", "Album"]),
    ("Which employees report directly to Andrew Adams?", ["Employee"]),
])
def test_relevant_tables_on_chinook_start_with_the_tables_the_question_names(db, question, expected_first):
    assert relevant_tables(db, question)[: len(expected_first)] == expected_first


def test_relevant_tables_finds_both_sides_of_a_join(db):
    found = relevant_tables(db, "Which genre has the most tracks?", limit=2)
    assert sorted(found) == ["Genre", "Track"]
    found = relevant_tables(db, "List the names of playlists that contain more than 1000 tracks.", limit=3)
    assert sorted(found) == ["Playlist", "PlaylistTrack", "Track"]


def test_relevant_tables_respects_the_limit(db):
    question = "customers, employees, invoices, tracks, albums, artists and genres"
    assert len(relevant_tables(db, question)) == 5
    assert len(relevant_tables(db, question, limit=2)) == 2
    assert len(relevant_tables(db, question, limit=50)) >= 7


def test_relevant_tables_is_empty_when_no_word_matches(db):
    # "songs" are in Track, but word matching cannot know that
    assert relevant_tables(db, "How many songs are there?") == []


def test_read_links_follows_foreign_keys_both_ways(db):
    links = read_links(db)
    assert links["Album"] == {"Artist", "Track"}        # Album points at Artist, Track points at Album
    assert links["Artist"] == {"Album"}
    assert links["PlaylistTrack"] == {"Playlist", "Track"}
    assert links["Employee"] == {"Customer"}            # its key to itself (ReportsTo) is not a link


@pytest.mark.parametrize("tables, extra", [
    (["Artist", "Track"], ["Album"]),
    (["Playlist", "Track"], ["PlaylistTrack"]),
    (["Customer", "Track"], ["Invoice", "InvoiceLine"]),
    (["Genre", "Track"], []),                            # joined directly
    (["Track"], []),
    ([], []),
    (["Artist", "Genre", "Customer"], ["Album", "Track"]),  # Genre-Customer is too far apart, see below
])
def test_join_tables_on_chinook(db, tables, extra):
    assert join_tables(tables, read_links(db)) == extra


def test_join_tables_gives_up_on_far_apart_tables_unless_allowed(db):
    links = read_links(db)
    # Genre - Track - InvoiceLine - Invoice - Customer: three tables in between
    assert join_tables(["Genre", "Customer"], links) == []
    assert join_tables(["Genre", "Customer"], links, max_between=3) == ["Track", "InvoiceLine", "Invoice"]
    assert join_tables(["Artist", "Track"], links, max_between=0) == []


def test_join_tables_ignores_tables_with_no_path_between_them():
    links = {"a": {"b"}, "b": {"a"}, "island": set()}
    assert join_tables(["a", "island"], links) == []
    assert join_tables(["a", "not in the schema"], links) == []
