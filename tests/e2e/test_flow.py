"""One ward from setup to the last correction, through the real API, workers, database and storage.
TEST_DB=test_e2e uv run pytest tests/e2e/test_flow.py -x

The steps run in order and share one election. Everything is checked again after each of them."""
import random
from typing import Any

import pytest

from tests.e2e import paper as paper_
from tests.e2e.invariants import check_tables
from tests.e2e.moment import Moment, published
from tests.e2e.paper import Paper
from tests.e2e.people import START, Helper, everyone_works
from tests.e2e.stack import Stack
from tests.e2e.world import World

ELECTION, STATIONS, CANDIDATES = "made-up-ward", 36, 16
# What makes some stations special. All the others are ordinary.
NO_TOTAL, EMPTY_BOX, AI_UNSURE, PEOPLE_SPLIT, BAD_SUM, OVER, OTHER_REGISTER, SMALL_PHOTO = 3, 4, 5, 6, 7, 8, 9, 10
WARD_DIFFERS, LATE, SWAPPED, REPLACED, BUSY, HIDDEN_OVER, REGISTER_CUT = 11, 12, 13, 14, 15, 16, 17


def make_papers(rng: random.Random) -> list[Paper]:
    papers = []
    for n in range(STATIONS):
        cells = paper_.cells(rng, CANDIDATES, 500 + n)
        total = int(cells["total"])
        if n in (SWAPPED, AI_UNSURE, PEOPLE_SPLIT, WARD_DIFFERS, REPLACED):  # two numbers that cannot be confused
            cells |= {"candidate_1": "12", "candidate_2": "34", "candidate_3": "7"}
        if n == EMPTY_BOX:
            cells["candidate_4"] = ""
        total = sum(int(v or 0) for f, v in cells.items() if f.startswith("candidate_"))
        cells |= {"total": str(total), "valid": str(total)}
        cells |= {NO_TOTAL: {"total": ""}, BAD_SUM: {"total": str(total + 10)}, OTHER_REGISTER: {"registered": "444"},
                  OVER: {"rejected": "490"}, HIDDEN_OVER: {"rejected": "495"}}.get(n, {})
        paper = Paper(paper_.station_code(n), cells)
        papers.append(paper_.small_photo(paper) if n == SMALL_PHOTO else paper_.station_form(paper, as_jpeg=n % 4 != 0))
    return papers


@pytest.fixture(scope="module")
def world(stack: Stack) -> World:
    return World(stack, ELECTION, make_papers(random.Random(2027)))


def test_1_set_up_and_open(world: World) -> None:
    world.scraper.set_up([500 + n for n in range(STATIONS)], CANDIDATES)
    world.admin.open(ELECTION)
    m = Moment(world.stack)
    assert (len(m.t["stations"]), len(m.t["candidates"])) == (STATIONS, CANDIDATES)
    world.reader.check(m)
    assert m.recount()["candidate_1"] == (None, None, 0)  # no votes yet is not zero votes


def test_2_station_forms_are_read_by_ai(world: World) -> None:
    for n, p in enumerate(world.papers):
        world.stack.eyes.add(p)
        if n in (AI_UNSURE, PEOPLE_SPLIT):
            world.misread(n, {"candidate_2": "35"}, ("one",))
            world.misread(n, {"candidate_2": "?"}, ("strong",))
    world.misread(SWAPPED, {"candidate_1": "34", "candidate_2": "12"})  # adds up, so no check can notice
    world.misread(HIDDEN_OVER, {"rejected": "4"})
    world.wrong |= {(world.papers[SWAPPED].sha, "candidate_1"), (world.papers[SWAPPED].sha, "candidate_2"),
                    (world.papers[HIDDEN_OVER].sha, "rejected")}
    world.stack.ai.busy |= {(world.papers[BUSY].sha, "one"), (world.papers[BUSY].sha, "two")}
    for n, p in enumerate(world.papers):
        if n != LATE:
            assert world.scraper.upload(p)["current"], n
    m = world.check(every_form=True)
    waiting = {AI_UNSURE, PEOPLE_SPLIT, BAD_SUM, OVER, SMALL_PHOTO}
    for n in set(range(STATIONS)) - {LATE}:
        s = world.state(n, m)
        assert (s["tallied"], s["votes_status"]) == ((False, "needs_people") if n in waiting else (True, "ai_agreed")), (n, s["asked"])
    assert world.state(NO_TOTAL, m)["numbers"]["total"]["mark"] == "blank" and "total_left_blank" in world.state(NO_TOTAL, m)["flags"]
    assert world.state(EMPTY_BOX, m)["numbers"]["candidate_4"] | {"value": None, "mark": "blank"} == world.state(EMPTY_BOX, m)["numbers"]["candidate_4"]
    assert world.state(AI_UNSURE, m)["asked"] >= {"candidate_2"}
    assert world.state(SMALL_PHOTO, m)["asked"] == {"whole_form"}
    assert m.recount()["tallied"] == STATIONS - 1 - len(waiting)


def test_3_a_mark_keeps_the_votes(world: World) -> None:
    before = world.reader.check_total(Moment(world.stack))
    world.report(SWAPPED, "candidate_1")
    world.report(HIDDEN_OVER, "rejected")
    m = world.check()
    after = world.reader.check_total(m)
    assert [t["ai_look"] for t in m.live if t["reason"] == "report"] == ["done", "done"], "AI looks again at once"
    assert before and after and published(before) | {"under_review": 2} == published(after)
    assert world.state(SWAPPED, m)["numbers"]["candidate_1"]["under_review"]


def test_4_the_ward_form_is_compared(world: World) -> None:
    changed = {(world.papers[WARD_DIFFERS].code, "candidate_3"): "8"}
    listed = [p for n, p in enumerate(world.papers) if n != PEOPLE_SPLIT]  # else the ward form would answer it, and nobody would be asked
    assert world.scraper.upload(paper_.ward_form(listed, changed))["current"]
    m = world.check()
    rows = {r["row_code"]: r["result"] for r in m.t["comparisons"]}
    code = paper_.station_code
    assert rows[code(LATE)] == "station_form_missing" and rows[code(AI_UNSURE)] == "filled_in"
    unsure = world.state(AI_UNSURE, m)
    assert unsure["tallied"] and unsure["numbers"]["candidate_2"]["value"] == 34 and "filled_from_b" in unsure["flags"]
    assert {n for n in range(STATIONS) if rows[code(n)] == "differs"} == {EMPTY_BOX, WARD_DIFFERS, SWAPPED, HIDDEN_OVER, PEOPLE_SPLIT}
    assert world.state(WARD_DIFFERS, m)["asked"] == {"candidate_3", "valid"} and world.state(WARD_DIFFERS, m)["tallied"]
    world.verify_published_set()


def test_5_helpers_earn_trust_on_known_items(world: World) -> None:
    out = world.stack.run("-m", "app.known", "--limit", "60")
    assert "60 added" in out, out
    world.helpers = [Helper(world.stack, n).start() for n in range(1, 10)]
    careless, twin = Helper(world.stack, 10).start(), Helper(world.stack, 11, twin_of=1).start()
    careless.think = lambda sha, field, text: "999"
    split = world.papers[PEOPLE_SPLIT].sha
    for h in world.helpers:  # on one number, nobody sees the same
        h.think = lambda sha, field, text, n=h.n: str(100 + n) if (sha, field) == (split, "candidate_2") else text
    world.helpers += [careless, twin]
    for _ in range(5):
        for h in world.helpers:
            assert h.work()
    with world.stack.db() as c:
        trusted = c.execute("SELECT trusted, count(*) AS n FROM helpers GROUP BY 1 ORDER BY 1").fetchall()
    assert [(r["trusted"], r["n"]) for r in trusted] == [(False, 1), (True, 10)]
    world.check()


def test_6_helpers_agree_and_disagree(world: World) -> None:
    swapped, totals = world.papers[SWAPPED].sha, list[Any]()

    def look() -> None:
        """Between two answers: is a change waiting? Then the old numbers must still be the public ones."""
        with world.stack.db() as c:
            found = c.execute("SELECT 1 FROM proposed_results p JOIN form_versions v ON v.id = p.version_id WHERE sha256 = %s", (swapped,))
            if totals or not found.fetchone():
                return
        world.stack.quiet()
        m = Moment(world.stack)
        check_tables(m, world.wrong)
        world.reader.check(m)
        page = world.state(SWAPPED, m)
        totals.append((page["tallied"], page["numbers"]["candidate_1"]["value"], page["numbers"]["candidate_2"]["value"]))

    everyone_works(world.helpers, world.rng, look)
    assert totals == [(True, 34, 12)], "the old numbers must stay until every check on the form is done"
    m = world.check(every_form=True)
    s = world.state(SWAPPED, m)
    # The closer look at the marked number saw what people see. No AI ever saw their other number, so a reviewer must.
    assert (s["tallied"], s["numbers"]["candidate_1"]["value"], s["asked"]) == (True, 34, {"candidate_2"})
    for n in (AI_UNSURE, SMALL_PHOTO, EMPTY_BOX, WARD_DIFFERS):
        assert (world.state(n, m)["votes_status"], world.state(n, m)["tallied"]) == ("people_confirmed", True), n
    bad_sum = world.state(BAD_SUM, m)  # the ward form has the same votes, which settles nothing: volunteers were asked
    assert (bad_sum["votes_status"], bad_sum["tallied"], bad_sum["flags"]) == ("people_confirmed", True, ["sums_differ"])
    assert world.state(OTHER_REGISTER, m)["numbers"]["registered"] == {"mark": "being_checked"}, "the page shows the register's own"
    assert world.state(EMPTY_BOX, m)["numbers"]["candidate_4"]["mark"] == "blank"
    with_reviewer = {(m.versions[t["version_id"]]["sha256"], t["field"]) for t in m.live if t["state"] == "reviewer"}
    papers = world.papers
    assert with_reviewer == {(papers[PEOPLE_SPLIT].sha, "candidate_2"), (papers[OVER].sha, "whole_form"),
                             (swapped, "candidate_2"), (papers[HIDDEN_OVER].sha, "whole_form")}
    # Confirming more votes than voters leaves the old number counted. A form that never counted waits.
    old = world.state(HIDDEN_OVER, m)
    assert (old["tallied"], old["numbers"]["rejected"]["value"]) == (True, 4) and not world.state(OVER, m)["tallied"]


def test_7_a_reviewer_decides(world: World) -> None:
    world.wrong.clear()
    assert world.review_all()
    m = world.check()
    for n in (PEOPLE_SPLIT, OVER, HIDDEN_OVER):
        s = world.state(n, m)
        assert s["tallied"] and s["votes_status"] == "people_confirmed" and not s["asked"], (n, s["votes_status"], s["asked"])
    s = world.state(SWAPPED, m)
    assert (s["votes_status"], s["numbers"]["candidate_1"]["value"], s["numbers"]["candidate_2"]["value"]) == ("people_confirmed", 12, 34)
    assert [k["outcome"] for k in s["marks"]] == ["corrected"]
    assert world.state(PEOPLE_SPLIT, m)["numbers"]["candidate_2"]["value"] == 34
    assert world.state(HIDDEN_OVER, m)["numbers"]["rejected"]["value"] == 495
    assert "over_register" in world.state(HIDDEN_OVER, m)["flags"]
    assert m.recount()["tallied"] == STATIONS - 1
    world.verify_published_set()


def test_8_a_late_form(world: World) -> None:
    world.scraper.upload(world.papers[LATE])
    m = world.check()
    assert m.recount()["tallied"] == STATIONS and m.recount()["missing"] == 0
    assert {r["result"] for r in m.t["comparisons"] if r["row_code"] == paper_.station_code(LATE)} == {"matches"}


def test_9_a_replaced_form_and_the_old_one_again(world: World) -> None:
    old = world.papers[REPLACED]
    new = paper_.station_form(Paper(old.code, old.cells | {"candidate_1": "13", "candidate_2": "33"}))
    before = Moment(world.stack).recount()
    world.scraper.upload(new)
    m = world.check()
    assert world.state(REPLACED, m)["numbers"]["candidate_1"]["value"] == 13 and m.recount()["tallied"] == STATIONS
    world.scraper.upload(old)
    m = world.check()
    assert world.state(REPLACED, m)["image"]["sha256"] == old.sha
    assert m.recount() == before
    world.scraper.upload(new, at=START)  # an old sighting changes nothing
    assert world.check().recount() == before


def test_a_the_register_changes(world: World) -> None:
    n = REGISTER_CUT
    was = world.state(n)
    votes = was["numbers"]["total"]["value"]
    assert was["tallied"] and votes > 1
    sent = world.scraper.put("/polling-stations", [world.scraper.station(n, votes - 1)])
    assert sent["status"] == "waiting" and world.check().recount()["tallied"] == STATIONS
    done = world.admin.send("POST", f"/admin/approvals/{sent['change_id']}", json={"approve": True, "reason": "The register changed."})
    assert done.status_code == 200, done.text
    m = world.check()
    assert not world.state(n, m)["tallied"] and world.state(n, m)["asked"], "more votes than voters must wait for a reviewer"
    world.finish()
    s = world.state(n, world.check(every_form=True))
    assert s["tallied"] and "over_register" in s["flags"]
