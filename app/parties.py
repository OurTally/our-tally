"""The parties of Kenya, as the Registrar of Political Parties lists them. Elections keep the name that IEBC printed, and it
is looked up here. A party that changed its name has a line for each name, all with the same code. One that kept its name but
changed its symbol has the old one in `before`, for the elections held until then."""
import json
import re
from datetime import date
from pathlib import Path

from app.db import Row

LISTED: list[Row] = json.loads((Path(__file__).parent / "parties.json").read_text())
FACTS: Row = json.loads((Path(__file__).parent / "party_facts.json").read_text())
CHANGED = date(2026, 11, 30)  # the register that brought the symbols in place of those in `before`
INDEPENDENT = "independent"
NOTHING: Row = dict.fromkeys(("code", "name", "short", "colour", "symbol"))


def _slug(text: str) -> str:
    return re.sub("[^a-z0-9]+", "-", text.lower()).strip("-")


def _letters(name: str) -> str:
    return re.sub("[^a-z]", "", name.lower())


BY_NAME = {_letters(name): p for p in LISTED for name in (p["name"], *p["also"])}


def facts(slug: str) -> Row | None:
    """What the register says about a party, word for word. By address and not by code: a party's earlier name has what an older register said."""
    if not (found := FACTS["parties"].get(slug)):
        return None
    return {**{k: x for k, x in found.items() if k != "register"}, "source": FACTS["registers"][found["register"]]}


def party(name: str | None, held_on: date | None = None) -> Row:
    """`slug` is for the address of its page. `code` is null for an independent candidate, and for a party that is not listed. That one keeps its own name."""
    if not name or _letters(name) == INDEPENDENT:
        return {**NOTHING, "key": INDEPENDENT, "slug": INDEPENDENT}
    if p := BY_NAME.get(_letters(name)):
        if held_on and held_on < CHANGED:
            p = {**p, **p.get("before", {})}
        return {"key": p["code"], "slug": _slug(p["short"]), **{k: p[k] for k in ("code", "name", "short", "colour", "symbol")}}
    return {**NOTHING, "key": _slug(name), "slug": _slug(name), "name": name, "short": name}
