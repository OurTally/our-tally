# ruff: noqa: F401, F811
"""What search engines may show, and what WhatsApp and others show of a link."""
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
from test_pages import get, slug

from app import limits, pages
from app.addresses import Place
from app.config import settings
from app.main import app
from app.routes import places
from app.routes import web as routes_web
from app.words import when
from tests.ui.lead_cases import CASES, NAMES


def test_nothing_may_be_searched_until_it_is_switched_on(site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    site.settled(A1)
    e = slug(site)
    results = [f"/{e}/president", f"/{e}/president/tana/bura/chewele", "/faq", "/find", "/corrections", "/downloads"]
    hidden = ["/help", "/admin", "/review", "/names", "/leaderboard", "/elections", "/results", "/nothing", "/healthz", "/openapi.json",
              "/web/style.css", f"/{e}/president/tana/bura/chewele/example-primary-school/stream-1", f"/station/{station(site)}"]
    assert settings.search_on is False
    for path in results + hidden:
        assert site.web.get(path, headers={"Accept": "text/html"}).headers["x-robots-tag"] == "noindex", path
    monkeypatch.setattr(settings, "search_on", True)
    for path in results:
        assert site.web.get(path).headers["x-robots-tag"] == "max-image-preview:large", path
    for path in hidden:
        assert site.web.get(path, headers={"Accept": "text/html"}).headers["x-robots-tag"] == "noindex", path


def station(site: Site) -> int:
    return int(sql("SELECT id FROM stations WHERE election_id = %s AND code = %s", site.id, A3)[0]["id"])


def test_a_preview_has_what_whatsapp_needs(site: Site) -> None:
    site.settled(A1)
    e = slug(site)
    for path in ("/", "/faq", "/find", f"/{e}/president/tana", f"/{e}/president/tana/bura/chewele/example-primary-school/stream-1"):
        page = get(site, path)
        tags = dict(re.findall(r'<meta property="(og:[\w:]+)" content="([^"]*)">', page))
        assert all(tags.get(f"og:{k}") for k in ("title", "description", "image", "url", "image:alt", "image:width")), path
        assert "fficial" in tags["og:description"] or path == "/find"
        picture = site.web.get(tags["og:image"])
        assert picture.headers["content-type"] == "image/png" and len(picture.content) < 300_000
        titles = re.findall(r"<title>(.*?)</title>", page)
        assert len(titles) == 1 and titles[0].endswith(" | OurTally") and "{" not in titles[0] + tags["og:description"]


def test_a_shared_level_has_a_preview_of_its_own(web: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def tags(path: str) -> dict[str, str]:
        r = web.get(path)
        assert r.headers["x-robots-tag"] == "noindex" and '<link rel="canonical" href="http://testserver/help">' in r.text
        return dict(re.findall(r'<meta property="(og:[\w:]+)" content="([^"]*)">', r.text))

    monkeypatch.setattr(settings, "search_on", True)  # also then it stays out of search
    monkeypatch.setitem(routes_web.STATIC, "share/level-7.png", routes_web.WEB / "share-1.png")
    seven = tags("/help?level=7")
    assert seven["og:title"] == "Level 7. Can you beat it?" and "ot official" in seven["og:description"]
    assert seven["og:url"] == "http://testserver/help?level=7" and seven["og:image"] == "http://testserver/web/share/level-7.png"
    assert web.get(seven["og:image"]).headers["content-type"] == "image/png"
    assert tags("/help?level=7&read=40&name=x") == seven  # nothing else from the link is shown
    usual = tags("/help")
    for wrong in ("0", "51", "007", "7.5", "-1", "x", "\u0667", "7<b>", ""):
        assert tags(f"/help?level={wrong}") == usual, wrong


def test_a_preview_names_the_election() -> None:
    county, seat, ward = ({"kind": k, "name": n, "slug": n.lower()} for k, n in (("county", "Nyandarua"), ("constituency", "Ol Kalou"), ("ward", "Karau")))
    by = {"id": "x", "name": "Ol Kalou by-election", "slug": "by-election-2026-11", "held_on": date(2026, 11, 26)}
    whole = pages.area_head(Place(by, "mp", [county, seat]), "/x", True)
    part = pages.area_head(Place(by, "mp", [county, seat, ward]), "/x", True)
    assert whole.title == "Ol Kalou MP by-election 2026, volunteer tally"
    assert part.title == "Karau ward results, Ol Kalou by-election, volunteer tally"
    assert all(h.about.startswith("Ol Kalou by-election. Not official.") and "Kenya" not in h.title for h in (whole, part))
    general = {**by, "name": "General election 2027", "slug": "2027", "held_on": date(2027, 8, 10)}
    assert pages.area_head(Place(general, "president", [county]), "/x", True).title == "Nyandarua president results 2027, volunteer tally"


def test_a_program_that_checks_links_may_ask_for_the_headers_only(site: Site) -> None:
    site.status("open")
    for path in ("/", "/faq", f"/{slug(site)}/president"):
        r = site.web.head(path)
        assert r.status_code == 200 and not r.content
