# ruff: noqa: F401, F811
"""Phones keep our scripts for a year. After an update nobody may run an old script beside new ones, or read new texts with
an old script, and a page itself is never kept for long."""
import re
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from public_site import fresh_answers, our_address, roomy_limits, web

from app.routes import web as site

YEAR = "public, max-age=31536000, immutable"


@pytest.fixture
def files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A copy of web/ that a test may change."""
    copy = tmp_path / "web"
    shutil.copytree(site.WEB, copy)
    monkeypatch.setattr(site, "VERSIONED", {n: copy / n for n in site.VERSIONED})
    monkeypatch.setattr(site, "STATIC", {n: copy / n for n in site.STATIC})
    yield copy
    site._shell.cache_clear()


def wanted(web: TestClient, page: str = "/faq") -> list[str]:
    """Every script and style that a page asks for."""
    r = web.get(page)
    assert r.headers["cache-control"] in ("no-cache", "public, max-age=5")  # pages with numbers: 5 seconds
    return re.findall(r'(?:src|href)="(/web/[^"]+\.(?:js|css))"', r.text)


def test_all_files_of_a_page_have_one_version_and_are_kept(web: TestClient, files: Path) -> None:
    for page in ("/faq", "/find", "/help", "/review", "/admin", "/leaderboard", "/corrections", "/downloads", "/names"):
        asked = wanted(web, page)
        assert len({a.split("/")[2] for a in asked}) == 1 and asked[0].split("/")[2] == site.version(), page
        for path in asked:
            assert web.get(path).headers["cache-control"] == YEAR, path
    assert web.get("/web/js/common.js").headers["cache-control"] == "no-cache"
    assert web.get(f"/web/{site.version()}/js/none.js").status_code == 404


@pytest.mark.parametrize("changed", ["text/en/public.js", "js/common.js", "map/map.js", "style.css"])
def test_after_an_update_a_visitor_gets_only_new_files(web: TestClient, files: Path, changed: str) -> None:
    before = wanted(web)
    old = before[0].split("/")[2]
    text = (files / changed).read_text()
    (files / changed).write_text(text + "\n/* new */\n")
    after = wanted(web)
    assert not set(before) & set(after)  # not one address stays, so nothing old is taken from what the phone kept
    assert web.get(f"/web/{site.version()}/{changed}").text.endswith("/* new */\n")
    for name in ("js/home.js", "js/common.js", "text/en/public.js", "map/map.js", "map/data/kenya.json"):
        late = web.get(f"/web/{old}/{name}")  # a page opened before the update loads one more file
        assert late.status_code == 404 and late.headers["cache-control"] == "no-store", name
    style = web.get(f"/web/{old}/style.css")
    assert style.status_code == 200 and style.headers["cache-control"] == "no-cache"
    (files / changed).write_text(text)
    assert wanted(web) == before  # the same files again are the same version


def test_scripts_name_each_other_without_a_fixed_address() -> None:
    """A script that asks for "/web/js/..." would leave its version. Only the worker, whose address must stay, may."""
    for path in site.WEB.rglob("*.js"):
        found = re.findall(r'["`](/web/[^"`]*\.(?:js|css|json))["`]', path.read_text())
        assert set(found) <= {"/web/sw.js"}, path


def test_fonts_and_pictures_keep_their_address(web: TestClient) -> None:
    page = web.get("/faq").text
    fonts = set(re.findall(r"/web/fonts/[\w.-]+", page))
    assert fonts and all(f in (site.WEB / "style.css").read_text() for f in fonts)  # else a font is loaded twice
    assert 'content="http://testserver/web/share-1.png"' in page
