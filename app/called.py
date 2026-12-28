"""What a candidate is called at the top of a page. The same as web/js/called.js: tests/ui/lead_cases.py holds both to it.
The full names, as on the ballot, are in the table of candidates."""
import re
import unicodedata

from app.db import Row

TITLES = frozenset(["dr", "hon", "eng", "prof", "rev", "fr", "mr", "mrs", "ms", "miss", "mzee", "amb", "adv", "arch", "cpa", "fcpa", "capt", "col", "gen", "maj", "lt", "sgt", "rtd", "sen", "gov", "bishop", "pastor"])
INITIAL = re.compile(r"[^\W\d_]\.?|([^\W\d_]\.)+[^\W\d_]?")


def _plain(text: str) -> str:
    bare = "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.category(c).startswith("M"))
    return re.sub(r"[.,()]", "", bare).lower()


def _ends(c: Row) -> tuple[str, str]:
    """The first and the last name, without titles."""
    words = c["name"].split() or [""]
    while len(words) > 1 and _plain(words[0]) in TITLES:
        words.pop(0)
    return words[0], words[-1]


def _both(c: Row) -> str:
    return " ".join(dict.fromkeys(_ends(c)))


def first_and_last(one: Row, everyone: list[Row]) -> str:
    """"Sammy Waweru", or the full name when another candidate would be called the same."""
    same = any(c is not one and _plain(_both(c)) == _plain(_both(one)) for c in everyone)
    return str(one["name"]) if same else _both(one)


def short_name(one: Row, everyone: list[Row]) -> str:
    """"Sammy". When another candidate has that name, first or last: "Waweru", then "Sammy Waweru", then the full name."""
    taken = {_plain(word) for c in everyone if c is not one for word in _ends(c)}
    return next((w for w in _ends(one) if not INITIAL.fullmatch(w) and _plain(w) not in taken), None) or first_and_last(one, everyone)
