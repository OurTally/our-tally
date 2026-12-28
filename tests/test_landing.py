# ruff: noqa: F401, F811
"""The landing page of a by-election in one ward stays short."""
import pytest
from fastapi.testclient import TestClient
from public_site import A1, A2, A3, Site, account, auth, fresh_answers, our_address, roomy_limits, sql, station, web

from app.routes import pages

MCA = {"office": "mca", "area_kind": "ward", "area_code": "0094", "form_type": "36A"}
ONE = {"office": "mca", "area_code": "0094", "ballot_order": 1, "name": "Person 1"}


def test_the_landing_page_of_one_ward_links_to_its_list(web: TestClient, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    ward = Site(web, auth).places()
    for kind, rows in (("polling-stations", [station(A1), station(A2), station(A3)]), ("seats", [MCA]), ("candidates", [ONE])):
        assert ward.put(kind, rows).status_code == 200
    ward.status("open")
    real = pages.elections  # other tests leave their elections open
    monkeypatch.setattr(pages, "elections", lambda: [e for e in real() if e["id"] == ward.id])
    slug = sql("SELECT slug FROM elections WHERE id = %s", ward.id)[0]["slug"]
    link = f'<a class="button full" href="/{slug}/mca/tana/bura/chewele#places">See all 3 polling stations</a>'
    assert link in web.get("/").text
    assert link not in web.get(f"/{slug}/mca/tana/bura/chewele").text
