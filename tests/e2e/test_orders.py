"""Awkward orders of ordinary events: files replaced and restored while people check them, and late or shared files.
TEST_DB=test_e2e uv run pytest tests/e2e/test_orders.py

The tests share one small election, and each uses its own station."""
import random
from itertools import pairwise

import pytest

from tests.e2e import paper as paper_
from tests.e2e.moment import Moment
from tests.e2e.paper import Paper
from tests.e2e.people import START, Caller, Helper, everyone_works
from tests.e2e.stack import Stack
from tests.e2e.world import World

ELECTION, STATIONS, CANDIDATES, PEOPLE_READ = "awkward-orders", 10, 5, 0


@pytest.fixture(scope="module")
def world(stack: Stack) -> World:
    """A ward that is counted in full, with one form read by people, and ten helpers who earned trust."""
    rng = random.Random(2027)
    papers = [Paper(paper_.station_code(n), paper_.cells(rng, CANDIDATES, 400)) for n in range(STATIONS)]
    papers = [paper_.small_photo(p) if n == PEOPLE_READ else paper_.station_form(p, as_jpeg=True) for n, p in enumerate(papers)]
    w = World(stack, ELECTION, papers)
    w.scraper.set_up([400] * STATIONS, CANDIDATES)
    w.admin.open(ELECTION)
    for p in papers:
        w.scraper.upload(p)
    w.scraper.upload(paper_.ward_form(papers))
    stack.quiet()
    stack.run("-m", "app.known", "--limit", "60")
    w.helpers = [Helper(stack, n).start() for n in range(1, 11)]
    for _ in range(5):
        for h in w.helpers:
            assert h.work()
    w.finish()
    assert w.check(every_form=True).recount()["tallied"] == STATIONS
    return w


def test_1_a_form_people_read_is_replaced_and_restored_during_a_check(world: World) -> None:
    n = PEOPLE_READ
    old = world.papers[n]
    world.report(n, "candidate_1")
    world.scraper.upload(paper_.station_form(Paper(old.code, old.cells)))
    world.check()
    world.scraper.upload(old)
    world.check()
    world.finish()
    s = world.state(n, world.check())
    assert s["tallied"] and s["image"]["sha256"] == old.sha and not s["asked"]


def test_2_one_file_for_two_stations(world: World) -> None:
    n = 1
    world.scraper.upload(world.papers[n], url=world.papers[2].url)
    m = world.check()
    assert "same_file_two_stations" in world.state(n, m)["flags"] and m.recount()["tallied"] == STATIONS
    world.finish()
    s = world.state(n, world.check())
    assert s["tallied"] and "same_file_two_stations" in s["flags"]


def test_3_a_reviewer_refuses_a_file(world: World) -> None:
    n = 3
    for i in range(2):
        body = {"version_id": world.state(n)["version"], "problem": "bad_photo", "note": "a private note"}
        Caller(f"198.18.9.{i}", "someone else").post("/reports", body)
    m = world.check()
    assert world.state(n, m)["tallied"]
    for h in world.helpers:
        task = h.next()
        if task:
            h.send("POST", f"/claims/{task['claim_id']}/flag", json={"problem": "bad_photo"})
    world.check()
    while any(r.review(not_usable="Nobody can read this photo.") for r in world.reviewers):
        pass
    m = world.check(every_form=True)
    assert world.state(n, m)["votes_status"] == "not_usable" and m.recount()["missing"] == 1
    world.scraper.upload(world.papers[n])  # the same refused file
    assert world.check().recount()["missing"] == 1
    world.scraper.upload(paper_.station_form(Paper(world.papers[n].code, world.papers[n].cells), as_jpeg=False))
    assert world.check(every_form=True).recount()["tallied"] == STATIONS
    world.verify_published_set()


def test_4_no_public_change_without_an_audit_row(world: World) -> None:
    """People finish checking a number that a reviewer has just decided with the whole form."""
    n = 5
    world.report(n, "candidate_1")
    world.report(n, None, "other")
    world.stack.quiet()
    world.stack.ten_minutes_pass()

    def look() -> tuple[str, int, bool]:
        m = Moment(world.stack)
        s = world.state(n, m)
        return s["votes_status"], m.head, "whole_form" in {t["field"] for t in m.live if t["state"] == "reviewer"}

    for h in world.helpers:
        task = h.next()
        if task and task["kind"] == "whole_form" and not look()[2]:
            h.post(f"/claims/{task['claim_id']}/flag", {"problem": "wrong_form"})
    assert look()[2] and world.review_all(), "enough flags send it to a reviewer"
    seen = [look()]
    everyone_works(world.helpers, world.rng, lambda: seen.append(look()))
    world.check()
    assert seen[0][0] == "under_review" and seen[-1][0] == "people_confirmed"
    silent = [(a, b) for a, b in pairwise(seen) if a[0] != b[0] and a[1] == b[1]]
    assert not silent, f"the public status changed without a row in the log: {silent}"


def test_5_the_register_changes_while_a_file_is_replaced(world: World) -> None:
    """The register is checked against the current file only, so an older one that returns must be checked again."""
    n = 6
    old = world.papers[n]
    world.scraper.upload(paper_.station_form(Paper(old.code, old.cells | {"candidate_1": "0", "total": "3", "valid": "3", "rejected": "0"}
                                                   | {f"candidate_{k}": "0" for k in range(2, CANDIDATES + 1)} | {"candidate_2": "3"})))
    world.check()
    world.register(n, 5)
    assert world.state(n, world.check())["tallied"], "3 votes and 5 voters"
    world.scraper.upload(old)
    world.stack.quiet()
    s = world.state(n)
    world.register(n, 400)  # put right first, for the tests after this
    assert not s["tallied"] and s["asked"], "more votes than voters must wait for a reviewer"


def test_6_a_file_first_seen_late_then_published_again(world: World) -> None:
    n = 7
    now, older = world.papers[n], paper_.station_form(Paper(world.papers[n].code, world.papers[n].cells), as_jpeg=False)
    assert older.sha != now.sha
    assert not world.scraper.upload(older, at=START)["current"], "it was seen before the file we have"
    world.check()
    assert world.scraper.upload(older)["current"], "now it is the newest"
    s = world.state(n, world.check())
    assert s["tallied"]
