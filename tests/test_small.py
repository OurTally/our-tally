# ruff: noqa: F401, F811
"""A page that is open all night asks for the results again and again. What it has already is not sent again."""
import gzip

import pytest
from public_site import (
    A1,
    A2,
    Site,
    account,
    auth,
    fresh_answers,
    our_address,
    roomy_limits,
    site,
    web,
)


def test_results_are_sent_once_and_compressed(site: Site) -> None:
    site.settled(A1)
    path = f"/results?election={site.id}&seat={site.seat()}"
    first = site.web.get(path)
    assert first.headers["content-encoding"] == "gzip" and first.headers["vary"] == "Accept-Encoding"
    assert int(first.headers["content-length"]) < len(first.content)
    tag = first.headers["etag"]
    for sent in (tag, f"W/{tag}", f'"other", {tag}'):
        again = site.web.get(path, headers={"If-None-Match": sent})
        assert again.status_code == 304 and not again.content and again.headers["etag"] == tag
        assert again.headers["cache-control"] == first.headers["cache-control"] and again.headers["x-robots-tag"] == "noindex"
    plain = site.web.get(path, headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in plain.headers and plain.json() == first.json()


def test_new_votes_have_a_new_tag(site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.routes.public.KEEP", 0)
    site.settled(A1)
    path = f"/results?election={site.id}&seat={site.seat()}"
    tag = site.web.get(path).headers["etag"]
    site.status("draft")
    site.settled(A2)
    new = site.web.get(path, headers={"If-None-Match": tag})
    assert new.status_code == 200 and new.headers["etag"] != tag and new.json()["tallied"] == 2


def test_an_error_has_no_tag(site: Site) -> None:
    r = site.web.get("/results?election=none&seat=1", headers={"If-None-Match": "*"})
    assert r.status_code == 404 and "etag" not in r.headers and r.headers["cache-control"] == "no-store"
