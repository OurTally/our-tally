"""An election opens while some of its seats stay closed: their forms wait, unread and out of sight, until an admin confirms
the order of their candidates."""
# ruff: noqa: F401, F811 - fixtures are imported by name
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import psycopg
import pytest
from public_site import (
    A1,
    A2,
    A3,
    CANDIDATES,
    PRESIDENT,
    Site,
    account,
    ai,
    auth,
    form_of,
    fresh_answers,
    mark,
    our_address,
    photo,
    roomy_limits,
    site,
    sql,
    station,
    web,
)
from test_opening import READ, WHY, as_admin, jobs, report, small

from app import addresses, snapshots, storage
from app.db import Row, tx
from app.errors import Problem
from app.routes import admin_elections
from app.workers import form as reading

WARD = {"office": "mca", "area_kind": "ward", "area_code": "0094", "form_type": "36A"}
PEOPLE = [{**k, "office": "mca", "area_code": "0094", "name": f"Ward {k['name']}"} for k in CANDIDATES]


@pytest.fixture
def two(site: Site) -> Site:
    """A draft with a seat for president, confirmed, and one ward seat that is not."""
    small(site)
    for kind, rows in (("seats", [PRESIDENT, WARD]), ("candidates", PEOPLE)):
        assert site.put(kind, rows).status_code == 200
    assert confirm(site, "president").json() == {"confirmed": True, "open": False}
    return site


def seat(site: Site, office: str = "mca") -> Row:
    return next(s for s in site.web.get(f"/admin/elections/{site.id}/ballot-order").json()["seats"] if s["office"] == office)


def confirm(site: Site, office: str = "mca") -> Any:
    s = seat(site, office)
    return site.web.post(f"/admin/elections/{site.id}/ballot-order", json={"seat_id": s["seat_id"], "list_sha256": s["list_sha256"], **WHY})


def start(site: Site, closed: int) -> Any:
    return site.web.post(f"/admin/elections/{site.id}/open", json={"closed_seats": closed, **WHY})


def test_each_seat_that_is_not_confirmed_is_one_problem_and_they_come_last(two: Site) -> None:
    """The scraper counts on both. See CONTRACT.md."""
    two.put("seats", [{"office": "mp", "area_kind": "constituency", "area_code": "019", "form_type": "36A"}])  # wrong, and without candidates
    two.put("candidates", [{**PEOPLE[0], "ballot_order": 4}])  # a gap, and the same person twice
    r = report(two)
    codes = [p["code"] for p in r["problems"]]
    others = r["problem_count"] - len(r["seats_not_confirmed"])
    assert others == 3 and "ballot_order_not_confirmed" not in codes[:others]
    assert codes[others:] == ["ballot_order_not_confirmed"] * len(r["seats_not_confirmed"]) and len(codes[others:]) == 2
    assert not r["problems_cut"]


def test_only_seats_that_are_not_confirmed_may_stay_closed(two: Site) -> None:
    assert start(two, 0).json()["code"] == "seats_not_confirmed"  # an admin says how many stay closed
    two.put("seats", [{**PRESIDENT, "form_type": "35A"}])
    assert start(two, 1).json()["code"] == "setup_has_errors"
    two.put("seats", [PRESIDENT])
    two.put("candidates", [{**CANDIDATES[0], "name": "Someone else"}])  # now no seat is confirmed
    assert start(two, 2).json()["code"] == "setup_has_errors"
    assert confirm(two, "president").status_code == 200
    assert start(two, 1).json() == {"status": "open", "seats_open": 1, "seats_closed": 1}
    [row] = sql("SELECT detail FROM audit_log WHERE action = 'election_opened' AND detail->>'election_id' = %s", two.id)
    assert (row["detail"]["seats_open"], row["detail"]["seats_closed"]) == (1, 1)


def test_forms_of_a_closed_seat_wait_unread_and_are_read_once_when_it_opens(two: Site) -> None:
    early = two.version(two.upload(A1, form="36A"))
    assert start(two, 1).status_code == 200
    late, president = two.version(two.upload(A2, form="36A")), two.version(two.upload(A1))
    assert [jobs(v) for v in (early, late, president)] == [0, 0, 1]
    assert reading.load(late, 1, ["received"]) is None and reading.load(president, 1, ["received"]) is not None
    assert [s["office"] for s in report(two)["seats_not_confirmed"]] == ["mca"]
    assert mark(two.web, late).json()["code"] == "not_open_yet"

    assert confirm(two).json() == {"confirmed": True, "open": True}
    assert [jobs(v) for v in (early, late, president)] == [1, 1, 1] and report(two)["seats_not_confirmed"] == []
    assert confirm(two).json()["code"] == "seat_is_open"
    rows = sql("SELECT actor, action FROM audit_log WHERE detail->>'seat_id' = %s ORDER BY seq", str(seat(two)["seat_id"]))
    assert rows == [{"actor": "admin", "action": "ballot_order_confirmed"}, {"actor": "admin", "action": "seat_opened"}]


def test_a_file_at_two_stations_is_still_read_when_its_seat_opens(two: Site) -> None:
    """Else nothing compares its printed code with the station that it was posted for."""
    data = photo()
    v = two.version(two.upload(A1, data, form="36A"))
    two.upload(A2, data, 1, form="36A")
    assert start(two, 1).status_code == 200 and confirm(two).status_code == 200
    assert two.form(v)["flags"] == ["same_file_two_stations"] and jobs(v) == 1
    assert reading.load(v, 1, ["received"]) is not None
    assert sql("SELECT kind, reason, state FROM tasks WHERE version_id = %s", v) == [{"kind": "whole_form", "reason": "doubt", "state": "open"}]


def test_the_public_does_not_see_a_closed_seat(two: Site) -> None:
    v = two.version(two.upload(A1, form="36A"))
    ward = form_of(two.version(two.upload("004019009400000", form="36B")))
    start(two, 1)
    ai(two.version(two.upload(A1)), (45, 55))
    get, closed, form = two.web.get, seat(two)["seat_id"], form_of(v)
    seats = get(f"/elections/{two.id}/seats").json()
    assert seats["offices"] == ["president"] and seats["not_open"] == {"mca": 1} and len(seats["items"]) == 1
    for path in (f"/elections/{two.id}/seats/{closed}", f"/results?election={two.id}&seat={closed}"):
        assert (get(path).status_code, get(path).json()["code"]) == (404, "not_open_yet")
    assert [get(f"/forms/{form}{x}").status_code for x in ("", "/history", "/image")] == [404] * 3
    stream = get("/stations", params={"election": two.id}).json()["items"][0]
    assert stream["forms_total"] == 1 and [f["seat"] for f in get(f"/stations/{stream['id']}").json()["forms"]] == ["president"]
    assert get("/stations", params={"election": two.id, "office": "mca"}).json()["items"][0]["state"] is None
    assert get(f"/places?election={two.id}&office=mca").json()["items"][0]["forms_total"] == 0
    assert next(e for e in get("/elections", params={"limit": 2000}).json()["items"] if e["id"] == two.id)["form_types"] == ["34A"]
    assert "mca" not in get(f"/exports/{two.id}.csv").text and two.results()["tallied"] == 1
    assert v not in get("/audit", params={"after": sql("SELECT max(seq) - 60 AS n FROM audit_log")[0]["n"], "limit": 100}).text

    assert get(f"/elections/{two.id}/differences").json()["not_compared"]["waiting"] == 0 and get(f"/forms/{ward}/comparison").status_code == 404
    slug = sql("SELECT slug FROM elections WHERE id = %s", two.id)[0]["slug"]
    page = "mca/tana/bura/chewele/example-primary-school"
    with pytest.raises(Problem), tx() as c:
        addresses.find(c, slug, f"{page}/stream-1")
    place = f"results/{two.id}/{snapshots.publish(two.id)}"
    files = json.loads(storage.get(f"{place}/manifest.json"))["files"]
    assert "stations/mca.jsonl" not in files and not [f for f in files if v in storage.get(f"{place}/{f}").decode()]
    confirm(two)
    place = f"results/{two.id}/{snapshots.publish(two.id)}"
    assert v in storage.get(f"{place}/stations/mca.jsonl").decode() and get(f"/forms/{form}").status_code == 200
    assert get(f"/elections/{two.id}/differences").json()["not_compared"]["waiting"] == 1
    with tx() as c:
        assert addresses.find(c, slug, f"{page}/stream-1").form_id == form


def test_the_database_takes_no_vote_for_a_closed_seat(two: Site) -> None:
    v = two.version(two.upload(A1, form="36A"))
    start(two, 1)
    read = two.version(two.upload(A1))
    sql(READ, read)
    task = "INSERT INTO tasks (version_id, kind, field, reason, priority, answers_needed, max_answers) VALUES (%s, 'number', 'total', 'doubt', 1, 3, 9)"
    result = """INSERT INTO field_results (version_id, field, as_written, value, mark, settled_by, reading_ids)
                VALUES (%s, 'total', '1', 1, 'written', 'ai', ARRAY[1, 2])"""
    for query, version in ((READ, v), (task, v), (result, v), ("UPDATE form_versions SET votes_status = 'ai_agreed' WHERE id = %s", v),
                           (f"UPDATE form_versions SET form_id = '{form_of(v)}' WHERE id = %s", read)):
        with pytest.raises(psycopg.errors.CheckViolation, match="not open|does not support"):
            sql(query, version)
    mca, president = seat(two)["seat_id"], seat(two, "president")["seat_id"]
    with pytest.raises(psycopg.errors.CheckViolation, match="stays open"):
        sql("UPDATE seats SET opened_at = NULL WHERE id = %s", president)
    sql("UPDATE elections SET status = 'closed' WHERE id = %s", two.id)
    with pytest.raises(psycopg.errors.CheckViolation, match="only in an open election"):
        sql("UPDATE seats SET opened_at = now() WHERE id = %s", mca)


def test_the_list_of_a_closed_seat_is_corrected_after_the_election_opened(two: Site) -> None:
    two.put("candidates", [{**PEOPLE[0], "ballot_order": 3, "name": "Not On Ballot"}])
    two.upload(A1, form="36A")
    start(two, 1)
    remove = {"seat_id": seat(two)["seat_id"], "ballot_order": 1, "list_sha256": seat(two)["list_sha256"], **WHY}
    path = f"/admin/elections/{two.id}/remove-candidate"
    assert two.web.post(path, json=remove).json() == {"removed": True}
    assert confirm(two).json()["code"] == "setup_has_errors" and not seat(two)["open"]  # a gap: nothing is saved
    change = two.put("candidates", [PEOPLE[0]]).json()["change_id"]
    assert two.web.post(f"/admin/approvals/{change}", json={"approve": True, **WHY}).status_code == 200
    remove |= {"ballot_order": 3, "list_sha256": seat(two)["list_sha256"]}
    assert two.web.post(path, json=remove).status_code == 200 and confirm(two).json()["open"]
    remove |= {"ballot_order": 2, "list_sha256": seat(two)["list_sha256"]}
    assert two.web.post(path, json=remove).json()["code"] == "seat_is_open"


@pytest.mark.parametrize("round_", range(4))
def test_forms_that_arrive_while_a_seat_opens_are_queued_exactly_once(two: Site, round_: int, monkeypatch: pytest.MonkeyPatch) -> None:
    start(two, 1)
    ready, begin = seat(two), threading.Barrier(4)
    read = admin_elections.start_reading

    def slowly(c: Any, *args: Any) -> None:
        time.sleep(0.05 * round_)
        read(c, *args)
        time.sleep(0.05 * round_)

    monkeypatch.setattr(admin_elections, "start_reading", slowly)

    def send(code: str) -> str:
        begin.wait()
        time.sleep(0.02 * round_)
        return two.version(two.upload(code, form="36A"))

    def open_seat() -> Any:
        begin.wait()
        return two.web.post(f"/admin/elections/{two.id}/ballot-order",
                            json={"seat_id": ready["seat_id"], "list_sha256": ready["list_sha256"], **WHY}).json()

    with ThreadPoolExecutor(4) as pool:
        sent = [pool.submit(send, code) for code in (A1, A2, A3)]
        assert pool.submit(open_seat).result() == {"confirmed": True, "open": True}
        versions = [s.result() for s in sent]
    assert [jobs(v) for v in versions] == [1, 1, 1]


def test_a_file_linked_by_a_worker_while_the_seat_opens_is_not_lost(two: Site) -> None:
    """The worker does not hold the election. Linking locks the seat, so the opening waits for it, and then finds the file."""
    start(two, 1)
    lost = two.version(two.upload("004019009409901", form="36A"))
    sql("DELETE FROM procrastinate_jobs WHERE args->>'version_id' = %s", lost)  # that worker has it
    form = form_of(two.version(two.upload(A1, form="36A")))
    sql("UPDATE forms SET current_version_id = NULL WHERE id = %s", form)
    with ThreadPoolExecutor(1) as pool:
        with tx() as c:
            c.execute("UPDATE form_versions SET form_id = %s WHERE id = %s", (form, lost))
            c.execute("UPDATE forms SET current_version_id = %s WHERE id = %s", (lost, form))
            opened = pool.submit(confirm, two)
            time.sleep(0.5)
            assert not opened.done()
        assert opened.result().json()["open"]
    assert jobs(lost) == 1
