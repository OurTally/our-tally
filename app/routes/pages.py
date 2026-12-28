"""The public pages that hold numbers: results, forms and polling stations. The server writes them in full."""
from html import escape
from typing import Any

from fastapi import APIRouter, Request, Response
from starlette.convertors import StringConvertor, register_url_convertor
from starlette.exceptions import HTTPException

from app import addresses, find_page, form_pages, menu, pages, who_leads
from app.addresses import Place
from app.db import Row
from app.limits import limit
from app.pages import LEVEL, Head
from app.routes import forms, places, public
from app.routes.reads import FRESH, reporter_of
from app.routes.web import also_head, missing_page, show
from app.setup_kinds import Office
from app.shown import snapshot
from app.words import t


class Election(StringConvertor):
    regex = addresses.ELECTION


register_url_convertor("election", Election())
router = APIRouter(include_in_schema=False)
ALWAYS = "no-cache"  # a page that becomes another one as soon as a form arrives


def safely(request: Request, name: str, make: Any) -> Response:
    """When the numbers cannot be had now, the plain page is sent with the same status, and its script tries again."""
    try:
        limit("read", request, reporter_of(request))
        reply: Response = make()
        return reply
    except HTTPException as e:
        if e.status_code == 404:
            return missing_page(request)
        reply = show(request, name)
        reply.status_code = e.status_code
        reply.headers.update(e.headers or {})
        return reply


def go(address: str) -> Response:
    return Response(status_code=302, headers={"Location": address, "Cache-Control": ALWAYS})


def elections() -> list[Row]:
    """Newest first, without drafts."""
    found: list[Row] = []
    cursor: str | None = ""
    while cursor is not None:
        part = public.elections(cursor=cursor, limit=100)
        found += part["items"]
        cursor = part["next_cursor"]
    return sorted(found, key=lambda e: e["held_on"], reverse=True)


def offices(election: str) -> list[Office]:
    there = public.seats(election, office=None, area=None, cursor="0", limit=1)["offices"]
    return [o for o in addresses.OFFICES if o in there]


@router.get("/")
def home(request: Request) -> Response:
    """The newest election and its first office. With one place to choose from, as in a by-election, that place."""
    def make() -> Response:
        newest = next(iter(elections()), None)
        seats = offices(newest["id"]) if newest else []
        return results(request, Place(newest, seats[0]), at_home=True) if newest and seats else show(request, "home")
    return safely(request, "home", make)


@router.get("/{election:election}")
def one_election(request: Request, election: str) -> Response:
    def make() -> Response:
        seats = [o for e in elections() if e["slug"] == election for o in offices(e["id"])]
        if not seats and election == menu.GENERAL:
            return go(addresses.area(election, addresses.OFFICES[0], []))
        return go(addresses.area(election, seats[0], [])) if seats else missing_page(request)
    return safely(request, "home", make)


def upcoming(request: Request, office: str) -> Response:
    """The next general election, before anything of it is in our database."""
    name = t(f"office.{office}")
    head = Head(f"{name}, {t('menu.general')}", t("search.other.about"), addresses.area(menu.GENERAL, office, []))
    return show(request, "upcoming", head, fills={"<!--office-->": escape(name)})


@router.get("/{election:election}/{rest:path}")
def page(request: Request, election: str, rest: str) -> Response:
    def make() -> Response:
        if (right := rest.lower().rstrip("/")) != rest:
            return go(f"/{election}/{right}")
        office = rest.replace("-", "_")
        if election == menu.GENERAL and office in addresses.OFFICES and not any(e["slug"] == election for e in elections()):
            return upcoming(request, office)
        with snapshot() as c:
            place = addresses.find(c, election, rest)
        if place.moved:
            return go(place.moved)
        if place.form_id:
            return form_page(request, place)
        return station_page(request, place.station_id, place) if place.station_id else results(request, place)
    return safely(request, "home", make)


@router.get("/form/{form_id}")
def form(request: Request, form_id: str) -> Response:
    """The API and old messages name a form by its id. Its page has a readable address."""
    with snapshot() as c:
        address = addresses.form(c, form_id)
    return go(address) if address else missing_page(request)


@router.get("/compare/{form_id}")
def compare(request: Request, form_id: str) -> Response:
    with snapshot() as c:
        known = addresses.form(c, form_id)
    return show(request, "compare") if known else missing_page(request)


@router.get("/station/{station_id}")
def station(request: Request, station_id: str) -> Response:
    if not station_id.isascii() or not station_id.isdigit():
        return missing_page(request)
    return safely(request, "station", lambda: station_page(request, int(station_id), None))


def station_page(request: Request, station_id: int, place: Place | None) -> Response:
    """Without a place it is the page of a polling station for every seat."""
    s, office = places.station(station_id), place.office if place else None
    address, way = (request.url.path, pages.way_to(place, s["name"])) if place else (f"/station/{station_id}", "")
    return show(request, "station", form_pages.station_head(s, address), cache=ALWAYS,
                fills={'<div id="station">': f'{way}<div id="station" data-id="{station_id}" data-office="{office or ""}">'
                       + form_pages.station_body(s, office)})


def form_page(request: Request, place: Place) -> Response:
    f = forms.form(place.form_id or "")
    way = pages.way_to(place, form_pages.named(f) if f["station"] else t("form.name", type=f["form_type"]))
    return show(request, "form", form_pages.form_head(f, place), cache=FRESH,
                fills={'<div id="form">': f'{way}<div id="form" data-id="{f["id"]}">' + form_pages.form_body(f)})


# Results ------------------------------------------------------------------------------------------------------


def _areas(place: Place) -> list[Row]:
    """The areas inside the last one that have forms for this office."""
    parent = place.path[-1]["id"] if place.path else None
    found = public.areas(place.election["id"], parent=parent, office=place.office, cursor="", limit=2000)["items"]
    return [a for a in found if a["forms_total"] > 0]


def _result(place: Place) -> Row | None:
    """The votes, from the level where the seat is voted for downwards. Above it there is nothing to add up."""
    level = LEVEL[place.office]
    if len(place.path) < level:
        return None
    home = place.path[level - 1]["id"] if level else None
    seats = public.seats(place.election["id"], office=place.office, area=home, cursor="0", limit=2000)["items"]
    seat = next((s for s in seats if home is None or s["area"]["id"] == home), None)
    below = place.path[-1]["id"] if len(place.path) > level else None
    return public.results(place.election["id"], seat=seat["id"], area=below) if seat else None


def results(request: Request, place: Place, at_home: bool = False) -> Response:
    e, office = request.state.chosen = place.election["slug"], place.office
    inner = _areas(place) if len(place.path) < 3 else []
    only = []  # areas that were the only one to choose
    while len(inner) == 1 and len(place.path) < LEVEL[office]:
        only.append(len(place.path))
        place.path.append(inner[0])
        inner = _areas(place) if len(place.path) < 3 else []
    slugs = [a["slug"] for a in place.path]
    result = _result(place)
    far = result or {k: sum(a[k] for a in inner) for k in ("tallied", "waiting", "missing")}
    # Only pages that say something of their own: where a seat is voted for, and every level for president.
    own = result is not None and bool(result["candidates"]) and (office == "president" or len(slugs) == LEVEL[office])
    head = pages.area_head(place, addresses.area(e, office, slugs), own)
    if at_home and "by-election" not in e:
        head = Head(t("search.home.title", year=e[:4]), t("search.home.about", year=e[:4]), "/", t("search.share"), searchable=True)
    above = ["" if n in only else addresses.area(e, office, slugs[:n]) for n in range(len(slugs))]
    first = offices(place.election["id"])[0] == office  # then the address of the election leads to this seat
    links = pages.Links(["" if first and not any(above[:1]) else f"/{e}", *above, ""],
                        [(f"/{x['slug']}", x["name"]) for x in elections() if x["id"] != place.election["id"]])
    below = ""
    if len(slugs) == 3:  # the landing page of a by-election in one ward stays short: the list is on the ward's own page
        below = pages.to_stations(place, f"{addresses.area(e, office, slugs)}#places", sum(far[k] for k in ("tallied", "waiting", "missing"))) \
            if at_home else pages.to_stations(place, find_page.address(place))
    return show(request, "home", head, cache=FRESH, fills={
        "<!--area-->": pages.area_top(place, result, far, links), "<!--candidates-->": who_leads.candidates(result) if result else "",
        "<!--places-->": below if len(slugs) == 3 else
        pages.inside(place, [(addresses.area(e, office, [*slugs, a["slug"]]), a["name"], a) for a in inner])})


# Finding a polling station ------------------------------------------------------------------------------------


@router.get("/find")
def find(request: Request, election: str = "", office: str = "", at: str = "", q: str = "", cursor: str = "") -> Response:
    """The same addresses as web/js/find.js uses. What does not fit is left out, as there."""
    def make() -> Response:
        every = elections()
        chosen = next((e for e in every if election in (e["slug"], e["id"])), every[0] if every else None)
        seats = offices(chosen["id"]) if chosen else []
        if not chosen or not seats:
            return show(request, "find")
        place = Place(chosen, next((o for o in seats if o == office), seats[0]))
        request.state.chosen = chosen["slug"], place.office
        if len(q.strip()) > 1:
            running = [e for e in every if e["status"] == "open"]
            alone = cursor or not running or running == [chosen] or (election in (chosen["slug"], chosen["id"]) and chosen not in running)  # a cursor goes on in one list
            where = [place] if alone else [Place(e, place.office if place.office in has else has[0]) for e in running if (has := offices(e["id"]))]
            found = [_streams(p, q.strip(), cursor, not alone) for p in where]
            body = "".join(find_page.listed(*x) for x in found if x[0]) or f'<p class="message">{escape(t("find.none"))}</p>'
            return show(request, "find", fills={"<!--found-->": body, "<!--q-->": escape(q)}, cache=FRESH, searchable=False)
        wanted = at.split(".")
        while len(place.path) < 3:
            inner = _areas(place)
            one = inner[0] if len(inner) == 1 else next((a for a in inner if [str(a["id"])] == wanted[len(place.path):][:1]), None)
            if not one:
                break
            place.path.append(one)
        if len(place.path) == 3:
            links, more = _streams(place, "", cursor)
        else:
            links, more = [(find_page.address(Place(chosen, place.office, [*place.path, a])), a["name"], a) for a in inner], None
        others = [e for e in every if e["status"] == "open" and e is not chosen and (chosen["status"] == "open" or not election)]
        return show(request, "find", fills={"<!--choose-->": find_page.choose(place, links, more, others)}, cache=FRESH,
                    searchable=not request.url.query)
    return safely(request, "find", make)


def _streams(place: Place, q: str, cursor: str, name_it: bool = False) -> tuple[find_page.Links, str | None]:
    found = places.places(place.election["id"], q=q, area=place.path[-1]["id"] if place.path else None, office=place.office,
                          cursor=cursor, limit=50)
    following = found["next_cursor"]
    return find_page.streams(found["items"], bool(q), place.election["name"] if name_it else ""), find_page.address(place, q=q, cursor=following) if following else None


also_head(router)
