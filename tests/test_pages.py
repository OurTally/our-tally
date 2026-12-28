# ruff: noqa: F401, F811
"""What the server writes into the public pages: the right numbers, and nothing that must stay hidden or goes stale."""
import html
import re
from datetime import UTC, date, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from public_site import (
    A1,
    A2,
    A3,
    Site,
    account,
    ai,
    auth,
    form_of,
    fresh_answers,
    mark,
    our_address,
    roomy_limits,
    site,
    sql,
    web,
)

from app import limits, pages, who_leads
from app.addresses import Place
from app.config import settings
from app.main import app
from app.routes import pages as routes_pages
from app.routes import places
from app.routes import web as routes_web
from app.words import share, when
from tests.ui.lead_cases import BLANKS, CASES, NAMES, SHARES

HEAD = re.compile(r"<head>.*?</head>", re.DOTALL)
PEOPLE = ["Achieng Rosemary", "Barasa Peter", "Chebet Emmanuel"]


def slug(site: Site) -> str:
    return str(sql("SELECT slug FROM elections WHERE id = %s", site.id)[0]["slug"])


def get(site: Site, path: str, status: int = 200) -> str:
    r = site.web.get(path, headers={"Accept": "text/html"}, follow_redirects=False)
    assert r.status_code == status, (path, r.status_code, r.text[:300])
    assert r.headers["x-robots-tag"] == "noindex"
    return r.text


def text(page: str) -> str:
    main = page[page.index("<main"):page.index("</main>")]
    return " ".join(re.sub(r"<[^>]+>", " ", main).split())


@pytest.mark.parametrize(("votes", "said", "_"), CASES)
def test_the_headline_is_the_same_as_the_script_writes(votes: list[int], said: str, _: Any) -> None:
    rows = who_leads.ranked([{"name": n, "people_confirmed": v, "ai_agreed": None} for n, v in zip(PEOPLE, votes, strict=False)])
    assert said in who_leads.headline(rows, 5)


@pytest.mark.parametrize(("names", "said", "beside"), NAMES)
def test_the_leader_is_called_the_same_as_in_the_script(names: list[str], said: str, beside: list[str]) -> None:
    rows = who_leads.ranked([{"name": n, "people_confirmed": v, "ai_agreed": None} for n, v in zip(names, (900, 700, 5), strict=False)])
    assert who_leads.headline(rows, 5) == f"{said} by 200 votes"
    assert re.findall(r'class="who">([^<]*)', who_leads.two(rows)) == beside


@pytest.mark.parametrize(("votes", "everyone", "said"), SHARES)
def test_a_share_is_never_rounded_to_nothing_or_to_all(votes: int, everyone: int, said: str) -> None:
    assert share(votes, everyone) == said


def test_votes_read_by_ai_and_by_people_are_added() -> None:
    rows = who_leads.ranked([{"name": "A", "people_confirmed": 5, "ai_agreed": 1}, {"name": "B", "people_confirmed": None, "ai_agreed": 9}])
    assert who_leads.headline(rows, 1) == "B leads by 3 votes"
    assert who_leads.headline(rows, 0) == "No forms yet"


@pytest.mark.parametrize(("far", "said"), [((46228, 1, 0), "99% of forms tallied 1 waiting to be tallied. The lead can still change."),
                                           ((0, 3, 9), "0 of 12 forms tallied 3 waiting to be tallied, 9 missing. The lead can still change."),
                                           ((12, 0, 0), "All 12 forms tallied"), ((31, 5, 0), "31 of 36 forms tallied")])
def test_progress_is_never_rounded_up(far: tuple[int, int, int], said: str) -> None:
    shown = " ".join(re.sub(r"<[^>]+>", " ", pages.progress(dict(zip(("tallied", "waiting", "missing"), far, strict=True)), True)).split())
    assert shown.startswith(said)


def person(name: str, votes: int | None) -> dict[str, Any]:
    return {"name": name, "party": None, "people_confirmed": None, "ai_agreed": votes, "stations_without_a_number": 0 if votes is not None else 4}


@pytest.mark.parametrize(("votes", "said", "beside"), BLANKS)
def test_a_candidate_without_a_number_never_has_zero_votes(votes: list[int | None], said: str, beside: list[str]) -> None:
    result = {"candidates": [person(n, v) for n, v in zip(PEOPLE, votes, strict=False)]}
    rows = who_leads.ranked(result["candidates"])
    assert who_leads.headline(rows, 4) == said
    shown = text(f"<main>{who_leads.candidates(result, '/x.csv')}</main>")
    assert [" ".join(x) for x in re.findall(r"(Achieng|Barasa|Chebet) \w+ (No number on 4 forms – |[\d,]+ (?:[\d.]+% )?)", shown)] == [f"{x} " for x in beside]
    assert ("%" in who_leads.two(rows) and "<svg" in who_leads.two(rows)) == (votes[1] is not None or votes[2] is not None)


def test_a_time_is_nairobi_time() -> None:
    assert when(datetime(2026, 12, 28, 22, 7, tzinfo=UTC)) == "29 December 2026 at 01:07 Nairobi time"


def test_results_are_in_the_page_with_their_time_but_not_in_its_head(site: Site) -> None:
    site.settled(A1, (45, 55))
    e = slug(site)
    for path in (f"/{e}/president", f"/{e}/president/tana", f"/{e}/president/tana/bura", f"/{e}/president/tana/bura/chewele"):
        page = get(site, path)
        shown = text(page)
        assert "2 leads by 10 votes" in shown and "1 of 3 forms tallied" in shown and "2 missing" in shown, shown
        assert re.search(r"Updated \d+ \w+ 20\d\d at \d\d:\d\d Nairobi time\.", shown)
        assert re.search(r"Person 2 P2 55 55\.0% Person 1 P1 45 45\.0% Valid votes 100 ", shown)
        h1 = re.findall(r"<h1.*?</h1>", page, re.DOTALL)
        assert len(h1) == 1 and "President" in h1[0] and "Person" not in h1[0]  # search engines may show it as our title
        head = HEAD.findall(page)[0]
        assert not re.search(r"Person|leads|tallied|Updated|\b(10|45|55)\b votes", head)
        assert "ot official" in head and f'<link rel="canonical" href="http://testserver{path}">' in head
        outside = re.sub(r"<(section)[^>]*data-nosnippet.*?</\1>", "", page, flags=re.DOTALL)
        assert "leads by" not in outside and "<b>55</b>" not in outside


def test_names_are_never_read_as_html(site: Site) -> None:
    site.settled(A1)
    sql("UPDATE candidates SET party = '<script>x</script>' WHERE name = 'Person 1' AND seat_id = %s", site.seat())
    sql("UPDATE areas SET name = '\"><img src=x>' WHERE election_id = %s AND kind = 'ward'", site.id)
    page = get(site, f"/{slug(site)}/president/tana/bura/chewele")
    assert "<script>x" not in page and "<img src=x>" not in page and "&lt;script&gt;x" in page


def test_a_form_that_is_being_checked_shows_no_number(site: Site) -> None:
    site.status("open")
    site.status("draft")
    version = site.version(site.upload(A1))
    site.status("open")
    path = f"/{slug(site)}/president/tana/bura/chewele/example-primary-school/stream-1"
    shown = text(get(site, path))
    assert shown.count("Waiting to be tallied") >= 8 and "Person 1" in shown
    ai(version, (45, 55))
    page = get(site, path)
    assert "Person 1 45" in text(page) and "55" not in re.sub(r"/web/\w+/", "", HEAD.findall(page)[0]).replace("1200", "")
    assert f'data-id="{form_of(version)}"' in page
    assert A1 not in text(page)  # people do not know station codes


def test_addresses_that_lead_somewhere_else(site: Site) -> None:
    version, e = site.settled(A1), slug(site)
    ward = f"/{e}/president/tana/bura/chewele"
    place = f"{ward}/example-primary-school"
    for path, to in ((f"/form/{form_of(version)}", f"{place}/stream-1"), (place, ward), (f"{ward}/", ward), (ward.upper(), ward),
                     (f"{place}-2/stream-1", f"{place}-2"), (f"/{e}", f"/{e}/president")):
        r = site.web.get(path, follow_redirects=False)
        assert (r.status_code, r.headers.get("location")) == (302, to), path
    for path in ("/form/none", "/compare/none", "/station/999999999", "/station/x", f"/{e}/governor", f"/{e}/president/nowhere", f"/{e}/king",
                 f"{ward}/nowhere", f"{place}/stream-9", f"{place}/stream-1/x", f"/{e}/president/form-34c", "/2099/president", "/2099"):
        assert "Page not found" in get(site, path, 404)


def test_a_stream_without_a_form_says_so_at_the_same_address(site: Site) -> None:
    site.status("open")
    path = f"/{slug(site)}/president/tana/bura/chewele/example-primary-school/stream-2"
    r = site.web.get(path)
    assert "President Missing" in text(r.text) and r.headers["cache-control"] == "no-cache"
    assert "Stream 2 of 2" in text(r.text)


def test_a_draft_has_no_page(site: Site) -> None:
    assert slug(site) == "None"
    site.settled(A1)
    e = slug(site)
    get(site, f"/{e}/president")
    site.status("draft")
    get(site, f"/{e}/president", 404)
    assert f"/{e}/" not in get(site, "/")


def test_the_page_is_sent_when_the_numbers_cannot_be_had(site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    site.settled(A1)
    monkeypatch.setitem(limits.LIMITS, "read", (0, 0, 60))
    r = site.web.get(f"/{slug(site)}/president")
    assert r.status_code == 429 and "retry-after" in r.headers and "home.js" in r.text and "leads by" not in r.text


def only(monkeypatch: pytest.MonkeyPatch, *sites: Site) -> None:
    """Other tests leave their elections open. The search looks in every open one."""
    real, ours = routes_pages.elections, [s.id for s in sites]
    monkeypatch.setattr(routes_pages, "elections", lambda: [e for e in real() if e["id"] in ours])


def test_a_name_is_looked_up_in_every_open_election(site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    other = Site(site.web, site.auth).ready()
    for s, name in ((site, "Bura by-election"), (other, "Chewele by-election")):
        s.status("open")
        sql("UPDATE elections SET name = %s WHERE id = %s", name, s.id)
    only(monkeypatch, site, other)
    page = get(site, "/find?q=example")
    assert [text(page).count(name) for name in ("Bura by-election", "Chewele by-election")] == [3, 3]
    assert f'href="/{slug(site)}/president' in page and f'href="/{slug(other)}/president' in page
    chosen = get(site, f"/find?election={other.id}")
    assert "Chewele by-election. Other elections: Bura by-election" in text(chosen) and f'href="/find?election={site.id}"' in chosen
    other.status("closed")
    assert "Chewele by-election" not in text(get(site, "/find?q=example"))


def test_a_polling_station_is_found_without_scripts(site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    site.status("open")
    only(monkeypatch, site)
    ward = "/find?election=" + site.id
    page = get(site, ward + "&q=example")  # as the form on the page sends it
    assert 'value="example"' in page and text(page).count("Example Primary School") == 3 and "Stream 2 of 2" in text(page)
    assert f'href="/{slug(site)}/president/tana/bura/chewele/example-primary-school/stream-2"' in page
    county = re.findall(r'href="(/find\?[^"]*at=[^"]*)"', get(site, ward))
    assert not county  # there is only one ward, so its polling stations are here at once
    assert "Polling stations in Chewele" in text(get(site, ward))
    assert "No match" in text(get(site, ward + "&q=zzz"))
    assert "&quot;&gt;&lt;x" in get(site, ward + "&q=%22><x")


def test_a_ward_leads_to_its_polling_stations(site: Site) -> None:
    site.settled(A1)
    page = get(site, f"/{slug(site)}/president/tana/bura/chewele")
    link = re.findall(r'<a class="button full" href="([^"]+)">See each polling station in Chewele</a>', page)
    assert len(link) == 1
    assert "Polling stations in Chewele" in text(get(site, html.unescape(link[0])))


def test_a_long_list_goes_on_behind_a_link(site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    site.status("open")
    only(monkeypatch, site)
    real = places.places
    monkeypatch.setattr(places, "places", lambda *a, **k: real(*a, **k | {"limit": 1}))
    first = get(site, f"/find?election={site.id}&q=example")
    more = re.findall(r'href="(/find\?[^"]*cursor=[^"]*)"', first)
    assert len(more) == 1 and "stream-1" in first
    assert "example-primary-school-2" in get(site, html.unescape(more[0]))
