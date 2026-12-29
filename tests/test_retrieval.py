"""Schema retrieval tests -- plain word matching, nothing to download or call."""

import pytest

from t2s.retrieval import singular, words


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
