# ruff: noqa: F401, F811
"""An address, once given, always leads to the same place."""
import uuid

import psycopg
import pytest
from public_site import (
    A1,
    Site,
    account,
    auth,
    fresh_answers,
    our_address,
    roomy_limits,
    site,
    sql,
    station,
    web,
)


def slugs(site: Site) -> dict[str, str]:
    return {r["code"]: r["slug"] for r in sql("SELECT code, slug FROM stations WHERE election_id = %s", site.id)}


@pytest.mark.parametrize(("name", "slug"), [("Tana River", "tana-river"), ("MURANG'A", "muranga"), ("Murang’a", "muranga"),
    ("ELGEYO/MARAKWET", "elgeyo-marakwet"), ("THARAKA - NITHI", "tharaka-nithi"), (" Mt. Elgon ", "mt-elgon"), ("École 2", "ecole-2"), ("...", "place")])
def test_names_become_plain_letters(name: str, slug: str) -> None:
    assert sql("SELECT slug_of(%s) AS s", name)[0]["s"] == slug


def test_a_draft_has_no_addresses_and_opening_gives_them(site: Site) -> None:
    assert set(slugs(site).values()) == {None}
    site.status("open")
    first, second = "example-primary-school", "example-primary-school-2"  # another place with the same name in the ward
    assert slugs(site) == {A1: first, A1[:-1] + "2": first, "004019009403101": second}


def test_a_corrected_name_keeps_its_address(site: Site) -> None:
    site.status("open")
    before = slugs(site)
    site.change("polling-stations", [station(A1, name="Corrected School"), station("004019009403201", name="Another")])
    site.change("wards", [{"code": "0094", "name": "Corrected", "constituency_code": "019"}])
    assert slugs(site) == before | {"004019009403201": "another"}  # added while it was a draft again
    assert sql("SELECT name, slug FROM areas WHERE election_id = %s AND kind = 'ward'", site.id) == [{"name": "Corrected", "slug": "chewele"}]
    for table in ("areas", "stations"):
        with pytest.raises(psycopg.errors.CheckViolation, match="never changes"):
            sql(f"UPDATE {table} SET slug = 'other' WHERE election_id = %s AND slug IS NOT NULL", site.id)


def test_a_place_added_after_opening_gets_an_address(site: Site) -> None:
    site.status("open")
    assert sql("""INSERT INTO stations (election_id, ward_id, code, centre_code, centre_name, stream, registered_voters)
                  SELECT election_id, ward_id, left(code, 13) || '03', centre_code, 'Other name', 3, 5 FROM stations WHERE election_id = %s AND code = %s
                  RETURNING id""", site.id, A1)
    assert slugs(site)["004019009403003"] == "example-primary-school"  # a new stream of a place we know
    sql("""INSERT INTO stations (election_id, ward_id, code, centre_code, centre_name, stream, registered_voters)
           SELECT election_id, ward_id, left(code, 10) || '03201', '032', centre_name, 1, 5 FROM stations WHERE election_id = %s AND code = %s""", site.id, A1)
    assert slugs(site)["004019009403201"] == "example-primary-school-3"


def test_elections_in_one_month_have_different_addresses(web: None) -> None:
    def opened(election: str) -> str:
        sql("INSERT INTO elections (id, name, held_on, status) VALUES (%s, 'By', '2041-03-04', 'open')", election)
        return str(sql("SELECT slug FROM elections WHERE id = %s", election)[0]["slug"])

    assert [opened(f"by-{uuid.uuid4().hex[:12]}") for _ in range(2)] == ["by-election-2041-03", "by-election-2041-03-2"]


def test_the_api_gives_the_address_of_every_page(site: Site) -> None:
    version = site.settled(A1)
    e = sql("SELECT slug FROM elections WHERE id = %s", site.id)[0]["slug"]
    ward = f"/{e}/president/tana/bura/chewele"
    county = site.web.get(f"/elections/{site.id}/areas").json()["items"][0]
    assert county["slug"] == "tana"
    found = site.web.get("/places", params={"election": site.id}).json()["items"]
    assert [s["address"] for p in found for s in p["stations"]] == [f"{ward}/example-primary-school/stream-1", f"{ward}/example-primary-school/stream-2",
                                                                   f"{ward}/example-primary-school-2"]
    form = site.form(version)
    assert form["address"] == found[0]["stations"][0]["address"]
    assert site.web.get(f"/stations/{form['station']['id']}").json()["forms"][0]["address"] == form["address"]


def test_no_search_engine_may_show_anything_before_launch(site: Site) -> None:
    for path in ("/", "/faq", "/find", "/elections", "/admin", "/nothing", "/openapi.json", "/web/style.css"):
        assert site.web.get(path, headers={"Accept": "text/html"}).headers["x-robots-tag"] == "noindex", path
