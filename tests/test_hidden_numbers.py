"""A number that is still being checked is shown nowhere. The others on its form are."""
# ruff: noqa: F401, F811 - fixtures are imported by name
import csv
import json
import re
from typing import Any

import pytest
from psycopg.types.json import Jsonb
from public_replies import everything, reading
from public_site import (
    A1,
    A2,
    Site,
    account,
    auth,
    decide,
    figures,
    form_of,
    fresh_answers,
    mark,
    our_address,
    photo,
    roomy_limits,
    sql,
    val,
    web,
)
from public_site import open_site as site

from app import settle
from app.db import audit, tx


def test_numbers_being_checked_are_hidden_everywhere(site: Site) -> None:
    v = site.version(site.upload())
    reading(v, "first_pass", candidate_1=918273, detail_officer=645342)
    value = {"as_written": "918273", "value": 918273, "mark": "written"}
    with tx() as c:
        settle.open_task(c, v, "number", "candidate_1", "doubt")
        audit(c, "test", "one", {"version_id": v, "values": {"candidate_1": value}})
        audit(c, "test", "two", {"version_id": v, "field": "candidate_1", "new": value})
        audit(c, "test", "three", {"version_id": v, "deep": [{"answers": value}]})
    shown = everything(site, v)
    assert "918273" not in shown and "645342" not in shown and "secret-model-name" not in shown
    form = site.form(v)
    assert form["votes"][0]["mark"] == "being_checked" and "value" not in form["votes"][0]
    assert form["details"] == {"detail_officer": {"mark": "being_checked"}}


def test_reading_again_hides_the_old_numbers_in_the_log(site: Site) -> None:
    v = site.settled(votes=(123, 321))
    assert '"value":123' in everything(site, v)
    with tx() as c:
        settle.reprocess(c, v, "test")
    shown = everything(site, v)
    assert '"value":123' not in shown and '"value": 123' not in shown and '"123"' not in shown


def numbers_in(*replies: Any) -> set[int]:
    """Every whole number written anywhere in these replies, also inside text."""
    return {int(x) for r in replies for x in re.findall(r"(?<![\w.:-])\d{1,9}(?![\w.:-])", r.text)}


@pytest.mark.parametrize("hidden", ["candidate_1", "candidate_2", "total", "valid"])
@pytest.mark.parametrize("how", ["no answer yet", "asked again"])
def test_only_the_number_in_doubt_is_hidden(site: Site, hidden: str, how: str) -> None:
    truth = {"candidate_1": 7001, "candidate_2": 90002, "total": 97003, "valid": 97003}
    sql("UPDATE stations SET registered_voters = 500000 WHERE election_id = %s", site.id)
    v = site.settled(votes=(7001, 90002))
    if how == "no answer yet":
        sql("UPDATE form_versions SET votes_status = 'needs_people' WHERE id = %s", v)
        sql("DELETE FROM field_results WHERE version_id = %s AND field = %s", v, hidden)
    else:
        mark(site.web, v, field=hidden)
        sql("UPDATE form_versions SET votes_status = 'needs_people' WHERE id = %s", v)
    form, seq = form_of(v), sql("SELECT min(seq) - 1 AS n FROM audit_log WHERE detail->>'version_id' = %s", v)[0]["n"]
    get = site.web.get
    shown = numbers_in(get(f"/forms/{form}"), get(f"/forms/{form}/history"), get(f"/exports/{site.id}.csv"),
                       get(f"/audit?after={seq}&limit=2000"), get(f"/results?election={site.id}&seat={site.seat()}"),
                       get(f"/places?election={site.id}"), get(f"/stations?election={site.id}&office=president"),
                       get(f"/elections/{site.id}/areas?office=president"))
    same = [f for f in truth if truth[f] == truth[hidden]]  # the total is on the form twice
    assert (truth[hidden] in shown) is (len(same) > 1)
    page = site.form(v)
    cells = {x["candidate"]: x for x in page["votes"]} | {"total": page["total_valid_votes"], "valid": page["counts"]["valid"]}
    assert {f: x.get("value", x["mark"]) for f, x in cells.items()} == truth | {hidden: "being_checked"}
    assert page["counts"]["rejected"]["value"] == 3 and get(page["image"]["url"]).status_code == 200


def test_a_decision_that_waits_shows_nowhere(site: Site) -> None:
    v = site.settled()
    mark(site.web, v)
    decide(v, "candidate_1", {"candidate_1": val(271)}, "reviewer", "The photo says 271.")
    assert sql("SELECT value FROM proposed_results WHERE version_id = %s", v) == [{"value": 271}]
    shown = re.sub(r'"(seq|number)":\d+', "", everything(site, v))  # the log's own count may be 271 as well
    assert not re.search(r"(?<![0-9a-f])271(?![0-9a-f])", shown) and "photo says" not in shown
    form = site.form(v)
    assert (form["votes"][0]["value"], form["votes"][0]["under_review"]) == (45, True)
    assert [(m["outcome"], m["reason"]) for m in form["marks"]] == [("checking", None)]
    assert site.results()["candidates"][0]["ai_agreed"] == 45


def test_reasons_are_withheld_while_a_number_is_checked(site: Site) -> None:
    v = site.settled()
    mark(site.web, v, problem="wrong_form", field=None)
    decide(v, "whole_form", figures(46, 55, 101, 101, 500, 3, 0, 0), "reviewer", "It says 828282.")
    assert "828282" in everything(site, v) and site.form(v)["marks"][0]["reason"] == "It says 828282."
    sql("UPDATE form_versions SET votes_status = 'needs_people' WHERE id = %s", v)
    sql("DELETE FROM field_results WHERE version_id = %s AND field = 'candidate_2'", v)
    assert "828282" not in everything(site, v)


def test_comparison_hides_what_our_form_still_checks(site: Site) -> None:
    a, b = site.version(site.upload(A1)), site.version(site.upload("004019000000000", form="34B"))
    cells = {"candidate_1": {"as_written": "718", "value": 718, "mark": "written"}}
    with tx() as c:
        c.execute("INSERT INTO derived_rows (version_id, row_code, cells) VALUES (%s, %s, %s)", (b, A1, Jsonb(cells)))
        c.execute("INSERT INTO derived_rows (version_id, row_code, cells) VALUES (%s, %s, %s)", (b, A2, Jsonb(cells)))
        c.execute("INSERT INTO comparisons (version_id, row_code, a_version_id, result) VALUES (%s, %s, %s, 'not_settled_yet')",
                  (b, A1, a))
        c.execute("INSERT INTO comparisons (version_id, row_code, result) VALUES (%s, %s, 'station_form_missing')", (b, A2))
    one, two = site.web.get(f"/forms/{form_of(b)}/comparison").json()["rows"]
    assert one["cells"] == {"candidate_1": {"mark": "being_checked"}} == one["ours"]
    assert two["cells"]["candidate_1"]["value"] == 718
    found = site.web.get(f"/elections/{site.id}/differences").json()["items"]
    assert [r["row_code"] for r in found] == [A2]
    assert site.web.get(f"/forms/{form_of(a)}/comparison").json()["code"] == "not_derived"
