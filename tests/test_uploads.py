"""Files that arrive: stored once, linked to their form and queued."""
# ruff: noqa: F401, F811 - fixtures are imported by name
import io
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event
from typing import Any

import pytest
from public_site import (
    A1,
    A2,
    CANDIDATES,
    Site,
    account,
    auth,
    current,
    form_of,
    fresh_answers,
    our_address,
    photo,
    roomy_limits,
    sql,
    station,
    web,
)
from public_site import open_site as site

from app import open_file, storage
from app.config import settings
from app.db import tx
from app.errors import Problem
from app.routes.setup import apply_change


def test_a_new_file_is_stored_linked_and_queued(site: Site) -> None:
    site.status("open")
    data = photo()
    r = site.upload(data=data)
    assert r.status_code == 202 and r.json()["duplicate"] is False
    v = site.version(r)
    assert current(v)
    assert len(sql("SELECT 1 FROM procrastinate_jobs WHERE args->>'version_id' = %s", v)) == 1
    form = site.form(v)
    assert form["station"]["code"] == A1 and form["form_type"] == "34A" and form["tallied"] is False
    image = site.web.get(form["image"]["url"])
    assert image.content == data and image.headers["content-type"] == "image/jpeg"
    assert site.web.get(f"/forms/{form['id']}/image").content == data


def test_the_same_file_again_only_adds_a_sighting(site: Site) -> None:
    data = photo()
    first, again = site.upload(data=data), site.upload(data=data)
    assert again.status_code == 200 and again.json()["duplicate"] is True
    assert site.version(first) == site.version(again)
    assert len(sql("SELECT 1 FROM sightings WHERE version_id = %s", site.version(first))) == 2


def test_the_same_file_from_many_threads_at_once(site: Site) -> None:
    data = photo()
    with ThreadPoolExecutor(12) as pool:
        replies = list(pool.map(lambda _: site.upload(data=data), range(12)))
    assert sorted(r.status_code for r in replies) == [200] * 11 + [202]
    assert len({site.version(r) for r in replies}) == 1


def test_different_files_for_one_form_at_once(site: Site) -> None:
    with ThreadPoolExecutor(8) as pool:
        replies = list(pool.map(lambda n: site.upload(minutes=n), range(8)))
    versions = [site.version(r) for r in replies]
    assert [current(v) for v in versions] == [False] * 7 + [True]


def test_uploads_that_are_refused(site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    def code(**more: Any) -> tuple[int, str]:
        r = site.upload(**more)
        return r.status_code, r.json()["code"]

    assert code(sha256="0" * 64) == (422, "hash_mismatch")
    assert code(data=b"<html>") == (415, "wrong_type")
    assert code(data=b"") == (415, "wrong_type")
    assert code(data=b"\xff\xd8\xff" + bytes(15 * 1024 * 1024)) == (413, "too_large")
    assert code(data=b"\xff\xd8\xff" + bytes(17 * 1024 * 1024)) == (413, "too_large")
    assert code(election_id="no-such-election") == (422, "unknown_election")
    assert code(fetched_at=(datetime.now(UTC) + timedelta(days=1)).isoformat()) == (422, "fetched_in_future")
    for url in ("http://forms.iebc.or.ke/x.PDF", "https://forms.iebc.or.ke.evil.example/x", "https://evil.example/x",
                "https://forms.iebc.or.ke@evil.example/x", "https://evil.example\\@forms.iebc.or.ke/x",
                "https://forms.iebc.or.ke:8443/x", "https://[bad", "javascript:alert(1)"):
        assert code(source_url=url) == (422, "wrong_source"), url
    sql("UPDATE settings SET value = 'false' WHERE key = 'uploads_on'")
    try:
        assert code() == (503, "uploads_paused")
    finally:
        sql("UPDATE settings SET value = 'true' WHERE key = 'uploads_on'")


def test_a_file_that_cannot_be_opened_is_kept_but_never_current(site: Site) -> None:
    good = site.settled()
    whole = photo()
    huge = b"\x89PNG\r\n\x1a\n" + bytes.fromhex("0000000d49484452000186a0000186a00802000000") + bytes(40)
    for n, data in enumerate((whole[: len(whole) // 2], b"%PDF-1.7 not really", huge)):
        bad = site.version(site.upload(data=data, minutes=5 + n))
        assert current(good) and not current(bad) and form_of(bad) == form_of(good)
        row = sql("SELECT flags, storage_key FROM form_versions WHERE id = %s", bad)[0]
        assert row["flags"] == ["cannot_be_opened"] and storage.get(row["storage_key"]) == data
        assert sql("SELECT 1 FROM procrastinate_jobs WHERE args->>'version_id' = %s", bad) == []
        assert site.upload(data=data, minutes=20).status_code == 200 and current(good)
    assert current(site.version(site.upload(minutes=6)))  # a bad file does not stand in the way of a good one


def test_a_real_pdf_opens_and_a_busy_computer_is_not_a_bad_file(site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    import pypdfium2 as pdfium

    pdf, out = pdfium.PdfDocument.new(), io.BytesIO()
    pdf.new_page(595, 842)
    pdf.save(out)
    assert open_file.opens(out.getvalue(), "application/pdf")
    monkeypatch.setattr(open_file, "PATIENCE", 0.001)
    before = sql("SELECT count(*) AS n FROM form_versions")
    assert site.upload().json()["code"] == "busy" and sql("SELECT count(*) AS n FROM form_versions") == before


def test_nothing_is_recorded_when_storage_fails(site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    from botocore.exceptions import EndpointConnectionError

    def down(*_: Any) -> Any:
        raise EndpointConnectionError(endpoint_url="x")

    data = photo()
    with monkeypatch.context() as m:
        m.setattr(storage, "put_original", down)
        assert site.upload(data=data).json()["code"] == "storage_unavailable"
    assert site.upload(data=data).status_code == 202


def test_storage_that_hangs_holds_no_lock(site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    hanging, go_on, real = Event(), Event(), storage.put_original

    def slow(*args: Any) -> Any:
        hanging.set()
        assert go_on.wait(20)
        return real(*args)

    monkeypatch.setattr(storage, "put_original", slow)
    with ThreadPoolExecutor(1) as pool:
        sent = pool.submit(site.upload)
        try:
            assert hanging.wait(20)
            with tx() as c:  # everything an upload locks later is still free
                c.execute("SET LOCAL lock_timeout = '1s'")
                c.execute("LOCK TABLE form_versions, forms, sightings, service_accounts, audit_log IN ACCESS EXCLUSIVE MODE")
        finally:
            go_on.set()
        assert sent.result().status_code == 202


def test_ward_forms_link_and_closed_elections_do_not(site: Site) -> None:
    site.change("seats", [{"office": "mca", "area_kind": "ward", "area_code": "0094", "form_type": "36A"}])
    site.change("candidates", [{**CANDIDATES[0], "office": "mca", "area_code": "0094"}])
    form = site.form(site.version(site.upload("004019009400000", form="36B")))
    assert form["area"]["name"] == "Chewele" and form["station"] is None and form["seat"] == "mca"
    assert site.form(site.version(site.upload(A1, form="36A")))["seat"] == "mca"
    for unmatched in ("005019009400000", "004019009400001", "004019000000000"):
        assert form_of(site.version(site.upload(unmatched, form="36B"))) == "None", unmatched
    assert form_of(site.version(site.upload(election_id=None))) == "None"
    waiting = site.change("polling-stations", [station(A1, 777)])
    assert waiting.status_code == 200
    v, counts = site.version(site.upload(data=(data := photo()))), "SELECT (SELECT count(*) FROM sightings) AS s, (SELECT count(*) FROM form_versions) AS v"
    before = sql(counts)
    site.status("closed")
    assert site.upload(A2).json()["code"] == site.upload(A2, data, 9).json()["code"] == "election_closed"
    assert sql(counts) == before and current(v)
    with tx() as c, pytest.raises(Problem, match="closed"):
        apply_change(c, site.id, "polling-stations", [station(A1, 5)])
