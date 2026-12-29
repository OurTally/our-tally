"""The menus at the top of every page. What a person chose, the election and the seat, stands in the address, and the links
of every page carry it on. Nothing here asks the database, so the pages for bad days have the same menus."""
import re
from html import escape
from urllib.parse import urlencode

from fastapi import Request

from app.addresses import ELECTION, OFFICES
from app.words import t

GENERAL = "2027"  # the next general election, also while nothing of it is in our database
LAST = "2022"  # the one before it
KEEP = "find|help|leaderboard|faq|corrections|downloads"  # pages that keep the choice in their address


def chosen(request: Request) -> tuple[str, str]:
    """The election and the seat: what the page found out itself, otherwise what the address says. Anything else is left out."""
    if found := getattr(request.state, "chosen", None):
        return str(found[0]), str(found[1])
    named = re.match(rf"/({ELECTION})(?:/([a-z-]+))?(?:/|$)", request.url.path)
    election, office = named.groups() if named else (request.query_params.get("election", ""), request.query_params.get("office", ""))
    office = (office or "").replace("-", "_")
    return election if re.fullmatch(ELECTION, election) else "", office if office in OFFICES else ""


def fill(page: str, request: Request, now: str) -> str:
    """`now` is the address of the menu entry that the page belongs to."""
    election, office = chosen(request)
    page = page.replace("<!--menu-->", _menu(election, office, now, request.url.path))
    keep = urlencode({k: v for k, v in (("election", election), ("office", office)) if v})
    return re.sub(rf'href="/({KEEP})"', rf'href="/\1?{escape(keep)}"', page) if keep else page


def _menu(election: str, office: str, now: str, path: str) -> str:
    # Without a seat in the address, an election opens at its first seat: President when there is one.
    results = _link(f"/{election}", t("menu.home"), "page" if now == "/" else "")
    seats = [_link(_seat(election, office, o), t(f"office.{o}"), "true" if o == office else "") for o in OFFICES]
    by = election.startswith("by-") or path == "/by-elections"
    seat = (office or OFFICES[0]).replace("_", "-")
    kinds = [_link(f"/{GENERAL}/{seat}", t("menu.general"), "true" if election and not by and election != LAST else ""),
             _link(f"/{LAST}/{seat}", t("menu.last_general"), "true" if election == LAST else ""),
             _link("/by-elections", t("menu.by_elections"), "true" if by else "")]
    # A by-election is one race, so there the link goes to the last general election.
    general = election if election and not by else LAST
    at_parties = "page" if path == f"/{general}/parties" else "true" if path.startswith(f"/{general}/parties/") else ""
    parties = _link(f"/{general}/parties", t("party.title"), at_parties)
    others = [_link(at, t(f"menu.{name}"), "page" if now == at else "")
              for at, name in (("/find", "browse"), ("/help", "help"), ("/leaderboard", "leaders"), ("/faq", "faq"))]
    return "\n".join([f'<div class="drop">{_drop("election", kinds)}</div>', f'<div class="drop beside">{results}{_drop("seat", seats)}</div>', parties, *others])


def _seat(election: str, office: str, wanted: str) -> str:
    """Only the server knows which seats a by-election has, so /choose finds the right page."""
    if election and (wanted == office or not election.startswith("by-")):
        return f"/{election}/{wanted.replace('_', '-')}"
    return "/choose?" + urlencode({k: v for k, v in (("election", election), ("office", wanted)) if v})


def _link(address: str, name: str, current: str) -> str:
    return f'<a href="{escape(address)}"{f""" aria-current="{current}" """.rstrip() if current else ""}>{escape(name)}</a>'


def _drop(name: str, links: list[str]) -> str:
    text = escape(t(f"menu.{name}"))
    if name == "seat":  # beside the link to the results there is only an arrow
        text = f'<span class="hide-text">{text}</span>'
    return f'<details><summary>{text}</summary><ul>{"".join(f"<li>{x}</li>" for x in links)}</ul></details>'
