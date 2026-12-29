# ruff: noqa: F401, F811
"""What search engines are told: only pages they may show, and nothing before it is switched on."""
import json
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from public_site import A1, Site, account, auth, fresh_answers, our_address, roomy_limits, site, web
from test_pages import only, slug

from app.config import settings
from app.routes import public

SHOWN = "max-image-preview:large"


@pytest.fixture
def on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "search_on", True)


def addresses(site: Site) -> list[str]:
    public._kept.clear()
    reply = site.web.get("/sitemap.xml")
    assert reply.status_code == 200 and reply.headers["content-type"].startswith("application/xml")
    return re.findall(r"<loc>http://testserver(.*?)</loc>", reply.text)


def test_there_is_no_list_until_it_is_switched_on(site: Site) -> None:
    assert site.web.get("/sitemap.xml").status_code == 404
    robots = site.web.get("/robots.txt")
    assert robots.text == "User-agent: *\nDisallow:\n" and robots.headers["x-robots-tag"] == "noindex"  # they must be able to read noindex


def test_the_list_has_every_page_that_may_be_shown_and_no_other(site: Site, on: None) -> None:
    site.settled(A1)
    e = slug(site)
    ours = [a for a in addresses(site) if a.startswith(f"/{e}/")]
    at = f"/{e}/president"
    assert ours == [at, f"{at}/tana", f"{at}/tana/bura", f"{at}/tana/bura/chewele", f"/{e}/parties", f"/{e}/parties/p1", f"/{e}/parties/p2"]
    for a in [*ours, "/faq", "/find", "/by-elections"]:
        page = site.web.get(a, headers={"Accept": "text/html"}, follow_redirects=False)
        assert page.status_code == 200 and page.headers["x-robots-tag"] == SHOWN, a
        assert f'<link rel="canonical" href="http://testserver{a}">' in page.text, a  # never a page that says it is another one
    site.status("draft")
    assert not [a for a in addresses(site) if a.startswith(f"/{e}/")]


def test_robots_leaves_open_what_a_page_needs(site: Site, on: None) -> None:
    closed = re.findall("Disallow: (.*)", site.web.get("/robots.txt").text)
    assert closed and "Sitemap: http://testserver/sitemap.xml" in site.web.get("/robots.txt").text
    closed = [re.compile(re.escape(c).replace(r"\*", ".*")) for c in closed]
    for path in ("/web/js/home.js", "/config", "/elections", "/results?election=x&seat=1", "/elections/x/leaders?office=mp", "/elections/x/parties/uda", "/admin"):
        assert not any(c.match(path) for c in closed), path


def test_what_is_said_about_a_page_holds_no_votes(site: Site, on: None, monkeypatch: pytest.MonkeyPatch) -> None:
    site.settled(A1)
    only(monkeypatch, site)
    for path, kind in (("/", "WebSite"), (f"/{slug(site)}/president/tana", "BreadcrumbList"), (f"/{slug(site)}/parties/p1", "BreadcrumbList")):
        page = site.web.get(path).text
        found = re.findall(r'<script type="application/ld\+json">(.*?)</script>', page)
        assert len(found) == 1 and kind in found[0], path
        json.loads(found[0])
        assert not re.search(r"Person|votes tallied|leads", found[0].replace("Volunteers", "")), found[0]
