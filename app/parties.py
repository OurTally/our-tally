"""The parties of Kenya, as the Registrar of Political Parties lists them. Elections keep the name that IEBC printed, and it
is looked up here. A party that changed its name has a line for each name, all with the same code."""
import json
import re
from pathlib import Path

from app.db import Row

LISTED: list[Row] = json.loads((Path(__file__).parent / "parties.json").read_text())
INDEPENDENT = "independent"


def _letters(name: str) -> str:
    return re.sub("[^a-z]", "", name.lower())


BY_NAME = {_letters(name): p for p in LISTED for name in (p["name"], *p["also"])}


def party(name: str | None) -> Row:
    """`code` is null for an independent candidate, and for a party that is not listed. That one keeps its own name."""
    if not name or _letters(name) == INDEPENDENT:
        return {"key": INDEPENDENT, "code": None, "name": None, "short": None, "colour": None, "symbol": None}
    if p := BY_NAME.get(_letters(name)):
        return {"key": p["code"], **{k: p[k] for k in ("code", "name", "short", "colour", "symbol")}}
    return {"key": _letters(name), "code": None, "name": name, "short": name, "colour": None, "symbol": None}
