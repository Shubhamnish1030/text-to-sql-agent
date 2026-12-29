"""Pick the tables a question is probably about, by matching words.

The agent explores a schema through tools, which works well for a handful of
tables. With hundreds, even the list of names is long, and it helps to know
where to look first. This module ranks tables by the words a question shares
with their names and columns. It uses the standard library only: no
embeddings, no model call, no index to build.
"""

from __future__ import annotations

import re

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
