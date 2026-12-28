# ruff: noqa: F401, F811
"""GET /uploads: a scraper that lost its notes finds everything it sent again."""
from typing import Any

from public_site import (
    A1,
    A2,
    CANDIDATES,
    Site,
    account,
    auth,
    fresh_answers,
    our_address,
    photo,
    roomy_limits,
    site,
    web,
)

from app.service_accounts import create

NOWHERE = "004019009409901"  # no such station


def test_everything_that_was_sent_is_listed_with_its_place(site: Site) -> None:
    site.put("seats", [{"office": "mca", "area_kind": "ward", "area_code": "0094", "form_type": "36A"}])
    site.put("candidates", [{**CANDIDATES[0], "office": "mca", "area_code": "0094"}])
    data, lost = photo(), photo()
    sent = [site.upload(A1, data), site.upload("004019009400000", form="36B"), site.upload(NOWHERE, lost),
            site.upload(A1, data), site.upload(NOWHERE, lost, minutes=1)]
    other = Site(site.web, site.auth).ready()
    other.upload(A2)
    assert site.web.post(f"/uploads/{sent[0].json()['upload_id']}/disregarded", headers=site.auth).status_code == 200

    def get(election: str = site.id, **params: Any) -> Any:
        return site.web.get("/uploads", params={"election": election, **params}, headers=site.auth)

    items = get().json()["items"]
    assert [x["upload_id"] for x in items] == [r.json()["upload_id"] for r in sent] and get().json()["next_cursor"] is None
    names = {"county": "Tana", "constituency": "Bura", "ward": "Chewele"}
    station, ward, unknown, again, unknown_again = items
    assert station["place"]["stream"] == 1 and station["place"]["centre"] and names.items() <= station["place"].items()
    assert ward["place"] == names | {"centre": None, "stream": None}
    assert unknown["place"] is None and unknown["form_id"] is None and unknown_again["duplicate"] is True
    assert [x["disregarded"] for x in items] == [True, False, False, True, False]  # the same file, so the same form
    assert (station["duplicate"], again["duplicate"], station["current"]) == (False, True, True)
    assert station["source_url"].endswith(".PDF") and len(station["sha256"]) == 64 and station["fetched_at"] and station["seen_at"]
    # In parts, while new files arrive.
    first = get(limit=2).json()
    late = site.upload(A2)
    rest = get(after=first["next_cursor"]).json()
    assert [x["upload_id"] for x in first["items"] + rest["items"]] == [r.json()["upload_id"] for r in (*sent, late)]
    site.status("closed")
    assert len(get().json()["items"]) == 6 and len(get(other.id).json()["items"]) == 1
    assert get("no-such-election").json()["code"] == "unknown_election" and get(after="x").status_code == 400


def test_only_the_account_that_sent_them_sees_its_uploads(site: Site) -> None:
    site.upload()
    assert site.web.get("/uploads", params={"election": site.id}).status_code == 401
    login = site.web.post("/oauth/token", data={"grant_type": "client_credentials"}, auth=create("another scraper"))
    other = {"Authorization": f"Bearer {login.json()['access_token']}"}
    assert site.web.get("/uploads", params={"election": site.id}, headers=other).json()["items"] == []
