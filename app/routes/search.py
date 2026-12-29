"""For search engines: what they may ask for, and the addresses worth showing. Nothing is shown before SEARCH_ON is true."""
from collections import Counter
from html import escape

from fastapi import APIRouter, HTTPException, Request, Response

from app import addresses
from app.config import settings
from app.db import Row
from app.limits import limit
from app.pages import LEVEL
from app.parties import party
from app.routes.public import keep
from app.routes.reads import reporter_of
from app.routes.web import SEARCHED, STATIC, also_head, send
from app.shown import OPEN_SEAT, snapshot

router = APIRouter(include_in_schema=False)
MOST = 50_000  # addresses in one file
KEPT = "public, max-age=3600"
# Our scripts ask the API for numbers, so its addresses stay open: a page would look broken without them. The pages that must
# not be shown say noindex themselves, and a crawler has to read that. These only cost work.
ASIDE = ("/*?q=", "/*&q=", "/results/stream", "/claims/", "/choose")
# Every seat with candidates, and the areas with polling stations: the pages that people are led to.
SEATS = f"""SELECT e.slug, s.office::text, s.area_id FROM seats s JOIN elections e ON e.id = s.election_id
            WHERE e.status <> 'draft' AND {OPEN_SEAT} AND EXISTS (SELECT 1 FROM candidates k WHERE k.seat_id = s.id)"""
AREAS = """SELECT a.id, a.parent_id, a.kind::text, a.slug, e.slug AS election FROM areas a JOIN elections e ON e.id = a.election_id WHERE e.status <> 'draft'"""
PARTIES = f"""SELECT DISTINCT e.slug, e.held_on, k.party FROM candidates k JOIN seats s ON s.id = k.seat_id JOIN elections e ON e.id = s.election_id
              WHERE e.status <> 'draft' AND e.slug NOT LIKE 'by-%' AND {OPEN_SEAT}"""


@router.get("/robots.txt")
def robots(request: Request) -> Response:
    lines = ["User-agent: *"]
    if settings.search_on:
        lines += [*(f"Disallow: {a}" for a in ASIDE), "", f"Sitemap: {settings.site_url.rstrip('/')}/sitemap.xml"]
    else:
        lines.append("Disallow:")  # nothing is closed: a crawler must be able to read that every page says noindex
    return send(request, ("\n".join(lines) + "\n").encode(), "text/plain", KEPT if settings.search_on else "no-cache")


@router.get("/favicon.ico")
def favicon(request: Request) -> Response:
    return send(request, STATIC["favicon.ico"].read_bytes(), "image/x-icon", "public, max-age=86400")


@router.get("/sitemap.xml")
def sitemap(request: Request, part: int = 0) -> Response:
    if not settings.search_on:
        raise HTTPException(404)
    limit("read", request, reporter_of(request))
    found, ours = keep(("sitemap",), _addresses)["addresses"], settings.site_url.rstrip("/")
    parts = range(1, -(-len(found) // MOST) + 1)
    if len(parts) > 1 and not part:
        kind, inside = "sitemapindex", "".join(f"<sitemap><loc>{ours}/sitemap.xml?part={n}</loc></sitemap>\n" for n in parts)
    elif part and part not in parts:
        raise HTTPException(404)
    else:
        some = found[(max(part, 1) - 1) * MOST:][:MOST]
        kind, inside = "urlset", "".join(f"<url><loc>{escape(ours + a)}</loc></url>\n" for a in some)
    whole = f'<?xml version="1.0" encoding="UTF-8"?>\n<{kind} xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n{inside}</{kind}>\n'
    return send(request, whole.encode(), "application/xml", KEPT)


def _addresses() -> Row:
    """The pages of results are those that app/routes/pages.py marks as searchable: tests/test_search.py asks each of them."""
    with snapshot() as c:
        areas = {a["id"]: a for a in c.execute(AREAS)}
        lived_in = {s["ward_id"] for s in c.execute("SELECT DISTINCT ward_id FROM stations")}
        seats = c.execute(SEATS).fetchall()
        newest = c.execute("SELECT slug FROM elections WHERE status <> 'draft' ORDER BY held_on DESC, id LIMIT 1").fetchone()
        parties = {(p["slug"], party(p["party"], p["held_on"])["slug"]) for p in c.execute(PARTIES)}

    def way(area: int | None) -> tuple[str, ...]:
        """The slugs from the county down to this area."""
        found: list[str] = []
        while area and areas[area]["kind"] != "country":
            found.append(areas[area]["slug"])
            area = areas[area]["parent_id"]
        return tuple(reversed(found))

    wards: dict[tuple[str, tuple[str, ...]], list[tuple[str, ...]]] = {}  # those inside each area
    for ward in lived_in & areas.keys():
        w = way(ward)
        for n in range(4):
            wards.setdefault((areas[ward]["election"], w[:n]), []).append(w)
    pages_of: dict[tuple[str, str], set[tuple[str, ...]]] = {}  # (election, office): the wards that vote for such a seat
    for s in seats:
        pages_of.setdefault((s["slug"], s["office"]), set()).update(wards.get((s["slug"], way(s["area_id"])), []))
    # The first page is the newest election. A by-election has an address of its own.
    first = ["/"] if newest and not newest["slug"].startswith("by-") and any(s["slug"] == newest["slug"] for s in seats) else []
    found = [*first, *(f"/{name}" for name in SEARCHED)]
    for (election, office), inside in sorted(pages_of.items()):
        for n in range(LEVEL[office] + 1) if office != "president" else range(4):
            choices = Counter(w[:n] for w in {w[:n + 1] for w in inside})
            # With one place to choose from, the page is the one of that place.
            found += [addresses.area(election, office, list(p)) for p in sorted(choices) if n >= LEVEL[office] or choices[p] > 1]
    found += [f"/{e}/parties" for e in sorted({e for e, _ in parties})] + [f"/{e}/parties/{slug}" for e, slug in sorted(parties)]
    return {"addresses": found}


also_head(router)
