"""The words of the pages, for the server. They are the same files the scripts read: web/text/."""
import json
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

WEB = Path(__file__).resolve().parents[1] / "web"
FILES = sorted((WEB / "text" / "en").glob("*.js"))
NAIROBI = timezone(timedelta(hours=3))  # no summer time


@lru_cache(maxsize=2)
def _read(_changed: tuple[float, ...]) -> dict[str, Any]:
    return {k: v for f in FILES for k, v in json.loads(f.read_text().removeprefix("export default ").rstrip(";\n")).items()}


def words() -> dict[str, Any]:
    return _read(tuple(f.stat().st_mtime for f in FILES))


class _Values(dict[str, Any]):
    def __missing__(self, key: str) -> str:
        return ""


def t(name: str, values: Mapping[str, Any] | None = None, /, **more: Any) -> str:
    """The words called `name` with {braces} filled in, like t() in web/js/text.js. `n` chooses between one and many."""
    given = {**(values or {}), **more}
    text = words()[name]
    if not isinstance(text, str):
        text = text["one"] if given.get("n") == 1 and "one" in text else text["other"]
    shown = {k: num(v) if isinstance(v, int) else v for k, v in given.items()}
    return str(text.format_map(_Values(shown, site=words()["site.name"])))


def num(n: int) -> str:
    return f"{n:,}"


def rounded(n: int) -> tuple[str, str]:
    """The digits for a headline, and what goes with them: "4.53" and million, "209,000" and about, or the exact number
    below 10,000. The same as in web/js/lead.js."""
    if n < 10_000:
        return num(n), ""
    step = 10 ** (len(str(n)) - 3)
    near = (n + step // 2) // step * step
    return (f"{near / 1e6:.2f}", "million") if near >= 1_000_000 else (num(near), "about")


def share(votes: int, everyone: int) -> str:
    """A share of the votes. 0 and 100 are only said when they are exact. The same as in web/js/lead.js."""
    if not votes:
        return "0%"
    if votes * 1000 < everyone:
        return t("share.under")
    tenths = 1000 if votes == everyone else min(999, (2000 * votes + everyone) // (2 * everyone))
    return f"{tenths // 10}.{tenths % 10}%"


def in_words(n: int) -> str:
    text, kind = rounded(n)
    return t(f"number.{kind}", n=text) if kind else text


def when(at: datetime) -> str:
    here = at.astimezone(NAIROBI)
    return t("time.nairobi", time=f"{here.day} {here:%B %Y} at {here:%H:%M}")
