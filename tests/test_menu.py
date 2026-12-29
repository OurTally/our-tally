"""The menus for the election and the seat: every link leads to a page, and carries on what was chosen."""
import re

import pytest
from public_site import Site, account, auth, fresh_answers, roomy_limits, site, web
from test_pages import get, only, slug

from app import menu
from app.routes import pages

__all__ = ["account", "auth", "fresh_answers", "roomy_limits", "site", "web"]  # pytest finds its fixtures here


def test_the_menus_keep_the_choice(site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    site.status("open")
    only(monkeypatch, site)
    page = get(site, f"/{slug(site)}/president")
    kept = f"?election={slug(site)}&amp;office=president"
    assert all(f'href="/{name}{kept}"' in page for name in ("find", "help", "leaderboard", "faq", "corrections", "downloads"))
    assert f'href="/{slug(site)}" aria-current="page">Results' in page
    faq = get(site, "/faq" + kept.replace("&amp;", "&"))
    assert f'href="/{slug(site)}">Results' in faq and f'href="/{slug(site)}/president" aria-current="true"' in faq
    odd = get(site, '/faq?election="><script>&office=king')
    assert "<script>&" not in odd and 'href="/find"' in odd


def test_a_seat_opens_where_it_is_voted_for(site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    site.status("open")
    only(monkeypatch, site)
    to = lambda at: site.web.get(at, headers={"Accept": "text/html"}, follow_redirects=False).headers.get("location")
    assert to("/choose") == f"/{slug(site)}/president"
    monkeypatch.setattr(pages, "elections", list)
    assert to("/choose?office=governor") == f"/{menu.GENERAL}/governor"
    assert to(f"/{menu.GENERAL}") == f"/{menu.GENERAL}/president"
    assert re.search("Governor</h2>.*No forms yet", get(site, f"/{menu.GENERAL}/governor"), re.DOTALL)
    assert "No by-elections yet." in get(site, "/by-elections")


def test_the_menu_tells_two_general_elections_apart(site: Site) -> None:
    menus = get(site, f"/faq?election={menu.LAST}&office=governor")
    assert f'href="/{menu.LAST}/governor" aria-current="true">2022 general election' in menus
    assert f'href="/{menu.GENERAL}/governor">General election' in menus


def test_the_parties_of_a_general_election_have_pages(site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    site.status("open")
    only(monkeypatch, site)
    at = f"/{slug(site)}/parties"
    assert f'href="{at}" aria-current="page">Parties' in get(site, at)
    one = get(site, at + "/p2")
    assert 'id="parties"' in one and "<title>P2, " in one and "not official" in one
    assert site.web.get(at + "/nobody", headers={"Accept": "text/html"}).status_code == 404
    assert f'href="/{menu.LAST}/parties">Parties' in get(site, "/faq?election=by-election-2025-11")
