"""What the server writes into /find: the places with a name, or the areas to choose from. For phones that run no scripts."""
from html import escape
from urllib.parse import urlencode

from app import pages
from app.addresses import Place
from app.db import Row
from app.words import t

Links = list[tuple[str, str, Row | None]]


def address(place: Place, **more: str) -> str:
    """`at` holds the ids of the areas, as web/js/find.js writes it."""
    at = ".".join(str(a["id"]) for a in place.path)
    return "/find?" + urlencode({k: v for k, v in {"election": place.election["slug"], "office": place.office, "at": at, **more}.items() if v})


def streams(found: list[Row], named: bool, election: str = "") -> Links:
    """One line for each stream. `named` adds the ward and county, for places that are not in one ward."""
    return [(s["address"], ", ".join([p["name"], *([t("station.stream_of", n=s["stream"], all=len(p["stations"]))] if len(p["stations"]) > 1 else []),
                                      *([t("find.in", ward=p["ward"], county=p["county"])] if named else []), *([election] if election else [])]), s)
            for p in found for s in p["stations"]]


def listed(links: Links, more: str | None) -> str:
    following = f'<p><a class="tap" href="{escape(more)}">{escape(t("button.more"))}</a></p>' if more else ""
    return f'<div data-server><ul class="rows">{pages.rows_of(links)}</ul>{following}</div>'


def choose(place: Place, links: Links, following: str | None, others: list[Row]) -> str:
    """`others`: the other open elections."""
    names = " ".join(f'<a href="/find?election={escape(e["slug"])}">{escape(e["name"])}</a>' for e in others)
    more = f". {escape(t('home.others'))} {names}" if others else ""
    other = f'<p class="others">{escape(place.election["name"])}, {escape(t(f"office.{place.office}"))}{more}</p>'
    return f"<h2>{escape(pages.inside_title(place))}</h2>{other}{listed(links, following)}"
