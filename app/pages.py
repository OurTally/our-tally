"""What the server writes into a page, so that a phone, a search engine or WhatsApp sees it without running a script.

The scripts in web/js/ load the newest numbers and draw the same things again, better. Every number here comes from the
functions behind the public API, which leave out what must stay hidden. No title, description or preview ever holds a
number of votes, a name or how much is tallied: they are kept by others for days, when the numbers have long changed."""
from collections.abc import Iterable
from dataclasses import dataclass
from html import escape

from app.addresses import Place
from app.config import settings
from app.db import Row
from app.who_leads import compared, headline, ranked, two
from app.words import in_words, t, when

LEVEL = {"president": 0, "governor": 1, "senator": 1, "woman_representative": 1, "mp": 2, "mca": 3}  # where the seat is voted for
NEXT = ("county", "constituency", "ward")


@dataclass(frozen=True)
class Head:
    title: str
    about: str
    address: str  # empty for a page that has none of its own
    share: str = ""  # the text of the preview, when it is not `about`
    picture: str = "share-1.png"  # in web/
    picture_says: str = ""
    shared_as: str = ""  # when a preview of its own is wanted at another address than `address`
    searchable: bool = False  # search engines may show it, once SEARCH_ON is true


def head(h: Head) -> str:
    ours = settings.site_url.rstrip("/")
    tags = {"og:type": "website", "og:site_name": t("site.name"), "og:locale": "en_GB",
            **({"og:url": ours + (h.shared_as or h.address)} if h.address else {}), "og:title": h.title, "og:description": h.share or h.about, "og:image": f"{ours}/web/{h.picture}",
            "og:image:type": "image/png", "og:image:width": "1200", "og:image:height": "630", "og:image:alt": h.picture_says or t("search.picture")}
    return "\n".join([
        f"<title>{escape(t('site.title', page=h.title))}</title>", f'<meta name="description" content="{escape(h.about)}">',
        *([f'<link rel="canonical" href="{escape(ours + h.address)}">'] if h.address else []),
        *(f'<meta property="{k}" content="{escape(v)}">' for k, v in tags.items()),
        '<meta name="twitter:card" content="summary_large_image">'])


def where(path: list[Row]) -> str:
    """"Chewani ward, Galole, Tana River County"."""
    names = [t(f"search.{a['kind']}", name=a["name"]) if a["kind"] != "constituency" else a["name"] for a in path]
    return ", ".join(reversed(names)) or t("home.kenya")


def area_head(place: Place, address: str, searchable: bool) -> Head:
    office, last = t(f"search.office.{place.office}"), place.path[-1] if place.path else None
    kind = "area.title" if last else "country.title"
    if place.election["slug"].startswith("by-"):  # the whole seat, or a part of it
        kind = "by_election.title" if len(place.path) == LEVEL[place.office] else "by_election.inside"
    name = where(place.path[-1:]) if last and last["kind"] == "ward" else last["name"] if last else t("home.kenya")
    return Head(t(f"search.{kind}", election=place.election["name"], place=name, office=office, year=str(place.election["held_on"].year)),
                t("search.area.about", election=place.election["name"], office=office, where=where(place.path)), address, t("search.share"), searchable=searchable)


# A results page -----------------------------------------------------------------------------------------------


def progress(far: Row, can_change: bool) -> str:
    tallied, waiting, missing = far["tallied"], far["waiting"], far["missing"]
    n = tallied + waiting + missing
    if not n:
        return ""
    percent = 100 * tallied // n  # rounded down, so 100% is never shown while one form is left
    title = (t("progress.all", n=n) if tallied == n else t("progress.none", n=n) if not tallied
             else t("progress.percent", percent=percent) if n > 999 and percent else t("progress.some", tallied=tallied, n=n))
    rest = ", ".join([*([t("progress.waiting", text=in_words(waiting))] if waiting else []),
                      *([t("progress.missing", text=in_words(missing))] if missing else [])])
    said = " ".join([f"{rest[0].upper()}{rest[1:]}.", *([t("progress.can_change")] if can_change else [])]) if rest else ""
    more = f"<p>{escape(said)}</p>" if rest and missing < n else ""  # when all are missing the title says it
    return (f'<section class="progress" data-nosnippet><div class="wrap"><h2>{escape(title)}</h2>{_bar(tallied, n)}{more}'
            f"{_turnout(far)}</div></section>")


def _bar(done: int, n: int) -> str:
    """An SVG, because our content policy lets no page set a width in its HTML."""
    return (f'<svg class="bar" viewBox="0 0 {n} 1" preserveAspectRatio="none" aria-hidden="true">'
            f'<rect class="done" width="{done}" height="1"/></svg>')


def _turnout(r: Row) -> str:
    if r.get("turnout") is None or not r["turnout_forms"]:
        return ""
    over = f'<p>{escape(t("turnout.over_forms", n=r["over_register"]))}</p>' if r["over_register"] else ""
    said = t("turnout.from", forms=r["turnout_forms"], n=r["forms_total"], voted=r["voted"], registered=r["turnout_registered_voters"])
    return (f'<details class="turnout"><summary>{escape(t("turnout.all", percent=int(r["turnout"] * 100 + 1e-9)))}</summary>'
            f"<p>{escape(said)}</p>{over}</details>")


@dataclass(frozen=True)
class Links:
    """What stands around the numbers. An empty address is a step that would lead straight back here."""

    above: list[str]  # Kenya, and every area above the last one
    others: list[tuple[str, str]]  # other seats: the address and the name
    elections: list[tuple[str, str]]  # and other elections


def area_top(place: Place, result: Row | None, far: Row, links: Links) -> str:
    office, rows = t(f"office.{place.office}"), ranked(result["candidates"]) if result else []
    steps = [f'<li><a href="{escape(a)}">{escape(name)}</a></li>' if a else f"<li><span>{escape(name)}</span></li>"
             for a, name in zip(links.above, [t("home.kenya"), *(p["name"] for p in place.path)], strict=False)]
    trail = (f'<nav class="trail" aria-label="{escape(t("home.where"))}"><ol class="wrap">{" ".join(steps)} '
             f'<li><b aria-current="page">{escape(place.path[-1]["name"])}</b></li></ol></nav>' if place.path else "")
    others = " ".join(f'<li><a href="{escape(a)}">{escape(name)}</a></li>' for a, name in links.others)
    seat = f'<details class="seat"><summary>{escape(office)}</summary><ul>{others}</ul></details>' if others else f"<p>{escape(office)}</p>"
    which = f'<div class="which"><p>{escape(place.election["name"])}</p> {seat}</div>'
    elections = ""
    if links.elections:
        elections = f'<p class="others">{escape(t("home.others"))} {" ".join(f"""<a href="{escape(a)}">{escape(name)}</a>""" for a, name in links.elections)}</p>'
    if result is None:
        choose = escape(t(f"home.choose_{NEXT[len(place.path)]}"))
        return f'{trail}<section class="wrap lead" data-server>{which}<h1>{choose}</h1>{elections}</section>' + progress(far, False)
    updated = f' {escape(t("home.updated", time=when(result["updated_at"])))}' if result["updated_at"] else ""
    return (f'{trail}<h1 class="hide-text">{escape(office)}, {escape(where(place.path))}</h1>'
            f'<section class="wrap lead" data-nosnippet data-server>{which}'
            f'<p class="headline">{escape(headline(rows, result["forms_total"] - result["missing"]))}</p>{two(rows)}'
            + (f'<p class="off">{escape(t("home.not_official"))}{updated}</p>' if result["tallied"] else "") + elections + "</section>"
            + progress(far, len(rows) > 1 and compared(rows) and bool(rows[0]["votes"])))


def rows_of(links: Iterable[tuple[str, str, Row | None]]) -> str:
    """Places, each with its address and how far its forms are."""
    return "\n".join(f'<li><a href="{escape(a)}"><b>{escape(name)}</b> <span>{escape(_far(far)) if far else ""}</span></a></li>'
                     for a, name, far in links)


def inside_title(place: Place) -> str:
    last = place.path[-1] if place.path else None
    if last and last["kind"] == "ward":
        return t("home.votes_where", name=last["name"])
    return t(f"home.in_{last['kind']}", name=last["name"]) if last else t("home.choose_county")


def to_stations(place: Place, address: str, count: int = 0) -> str:
    """The polling stations of a ward are on their own page. `count`: the landing page only says how many there are."""
    said = t("home.all_stations", n=count) if count else t("home.stations_in", name=place.path[-1]["name"])
    return f'<p><a class="button full" href="{escape(address)}">{escape(said)}</a></p>'


def inside(place: Place, links: list[tuple[str, str, Row | None]]) -> str:
    if not links:
        return ""
    items = "".join(f'<li><a href="{escape(a)}"><b>{escape(name)}</b> {_short(far) if far else ""}</a></li>' for a, name, far in links)
    rows = f'<ul class="rows areas" aria-label="{escape(t("progress.list"))}" data-server>{items}</ul>'
    long = f'<details class="long-list"><summary>{escape(t("home.show_list"))}</summary>{rows}</details>'
    return f"<h2>{escape(inside_title(place))}</h2><div id='map'></div>{long if len(links) > 12 else rows}"


def _short(far: Row) -> str:
    n = far["tallied"] + far["waiting"] + far["missing"]
    return f'{_bar(far["tallied"], n)} <span>{escape(t("progress.short", tallied=far["tallied"], n=n))}</span>' if n else ""


def _far(far: Row) -> str:
    n = far["tallied"] + far["waiting"] + far["missing"]
    if n == 1:
        return t(f"status.{'tallied' if far['tallied'] else 'waiting' if far['waiting'] else 'missing'}")
    return t("progress.of", tallied=far["tallied"], n=n)
