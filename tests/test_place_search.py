# ruff: noqa: F401, F811
"""What people type on a phone finds the right polling centre."""
from typing import Any

import pytest
from public_site import A1, Site, account, auth, fresh_answers, our_address, roomy_limits, station, web
from public_site import open_site as site

from app.place_search import words_of
from app.routes.admin import need_admin

MARY = "St. Mary Magdalene and All Saints Catholic Church Nursery School Grounds"
KIJIJI, MARYS, NGOMBENI = "Kijiji Primary School", "ST. MARY’S HALL", "Ng'ombeni Dispensary"
SHORT = "Moi Pri. Sch Center"
SOKO, CAFE, MIDDLE = "Mango Tree", "CAFÉ KÎTUÎ-NDOGO", "Old Kijijini Social Hall"


@pytest.fixture
def places(site: Site) -> Site:
    assert site.change("wards", [{"code": "0095", "name": "Bondeni/Soko Mjinga", "constituency_code": "019"}]).status_code == 200
    rows = [station(f"0040190094{n}101", name=name) for n, name in enumerate((KIJIJI, MARYS, NGOMBENI, CAFE, MIDDLE, SHORT), 71)]
    rows += [station("004019009582101", name=SOKO), station("004019009483102", name=NGOMBENI), station("004019009489101", name=MARY)]
    r = site.change("polling-stations", rows)
    assert r.status_code == 200, r.text
    return site


def found(site: Site, q: str, **params: Any) -> list[str]:
    r = site.web.get("/places", params={"election": site.id, "q": q, **params})
    assert r.status_code == 200, r.text
    return [x["name"] for x in r.json()["items"]]


def test_what_people_type_finds_the_place(places: Site) -> None:
    for typed, name in (("St Mary", MARY), ("all saints mary", MARY), ("primary kijiji", KIJIJI), ("kijíji", KIJIJI),
                        ("kijiji prim", KIJIJI), ("kijiji primary ", KIJIJI), ("KIJIJI   school", KIJIJI), ("st marys", MARYS),
                        ("st mary's", MARYS), ("st mary’s", MARYS), ("st maryʼs", MARYS), ("ngombeni", NGOMBENI),
                        ("ng'ombeni", NGOMBENI), ("ng’ombeni", NGOMBENI), ("ng`ombeni tana", NGOMBENI), ("soko mjinga", SOKO),
                        ("mjinga bondeni", SOKO), ("kitui cafe", CAFE), ("ndogo", CAFE), ("Kîtuî", CAFE), ("kitu\u0302i", CAFE), ("saint marys", MARYS), ("center moi", SHORT), ("moi primary school", SHORT), ("pri sch", SHORT)):
        assert name in found(places, typed), typed


def test_what_does_not_fit_is_not_found(places: Site) -> None:
    assert found(places, "kijiji secondary") == [] and MARYS not in found(places, "st mary magdalene")
    for nothing in ("zzz", "%", "_", "'", "...", "\\", "’", "% _"):
        assert found(places, nothing) == [], nothing
    everything = found(places, "")
    assert len(everything) > 7 and found(places, "  ") == everything and found(places, "", limit=2) == everything[:2]


def test_the_best_match_is_first_and_pages_keep_the_order(places: Site) -> None:
    whole = found(places, "kijiji")
    assert whole == [KIJIJI, MIDDLE] and found(places, "jini") == [MIDDLE]  # inside a word, after the others
    assert found(places, "mary")[-1] != KIJIJI and found(places, "s")
    paged, cursor = [], ""
    while cursor is not None:
        part = places.web.get("/places", params={"election": places.id, "q": "s", "limit": 2, "cursor": cursor}).json()
        paged += [x["name"] for x in part["items"]]
        cursor = part["next_cursor"]
    assert paged == found(places, "s")
    assert len(places.web.get("/places", params={"election": places.id, "q": "ngombeni"}).json()["items"]) == 2
    assert found(places, A1) and found(places, A1[:13]) == found(places, A1)


def test_an_approved_change_is_found_at_once(places: Site) -> None:
    assert found(places, "brand new") == []
    change = places.put("polling-stations", [station("004019009490101", name="Brand New Hall")]).json()["change_id"]
    assert found(places, "brand new") == []
    places.web.app.dependency_overrides[need_admin] = lambda: {"id": "x", "handle": "a", "role": "admin"}  # type: ignore[attr-defined]
    try:
        places.web.post(f"/admin/approvals/{change}", json={"approve": True, "reason": "A new hall was gazetted."}).raise_for_status()
    finally:
        places.web.app.dependency_overrides.clear()  # type: ignore[attr-defined]
    assert found(places, "brand new") == ["Brand New Hall"]


def test_words() -> None:
    assert words_of("ST. MARY’S Ng'ombeni/Çafé") == ["st", "marys", "ngombeni", "cafe"]
