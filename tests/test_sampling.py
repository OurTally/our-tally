"""Checking what the AI agreed on, against the real database."""
import hashlib
import json

from sampling_kit import CHECKED, VOTE_FIELDS, Election, confirm
from settle_kit import (
    BLANK,
    ask,
    cells,
    n,
    one,
    people,
    read_by,
    report,
    reviewer,
    settle_ai,
    tally,
    tasks,
    version,
    votes,
)

from app import handout, sampling, settle
from app.checks import Value
from app.db import tx
from app.shown import CONFIRMED


def test_the_sample_comes_first_and_can_be_proved_later() -> None:
    e = Election(12, forms=4, room=4 * VOTE_FIELDS)
    assert e.ask() == 4 * VOTE_FIELDS
    assert e.asked() == {v: {3} for v in e.ranked()[:4]}
    with tx() as c:
        seed = one(c, "SELECT seed FROM sampling WHERE election_id = %s", e.election)["seed"]
        promised = one(c, "SELECT * FROM audit_log WHERE action = 'sample_promised' AND detail->>'election_id' = %s", e.election)
        first = one(c, "SELECT min(seq) AS seq FROM audit_log WHERE action = 'settled' AND detail->>'version_id' = ANY(%s)", e.versions)
        assert promised["detail"]["sha256_of_seed"] == hashlib.sha256(seed.encode()).hexdigest()
        assert promised["detail"]["forms_for_each_office"] == 4 and promised["seq"] < first["seq"]
        assert one(c, "SELECT count(*) AS n FROM audit_log WHERE detail::text LIKE %s", f"%{seed}%")["n"] == 0
        sampling.promise(c, e.election)
        assert one(c, "SELECT seed FROM sampling WHERE election_id = %s", e.election)["seed"] == seed, "chosen only once"
        sampling.reveal(c, e.election)
        sampling.reveal(c, e.election)
    with tx() as c:
        assert one(c, "SELECT count(*) AS n FROM audit_log WHERE detail->>'seed' = %s", seed)["n"] == 1


def test_only_numbers_that_gave_ai_trouble_are_asked_about() -> None:
    """Volunteers have minutes. A number that every reading saw alike is not worth one of them."""
    e = Election(3, forms=0, counted=2)
    assert e.ask() == 0
    with tx() as c:
        read_by(c, e.versions[1], 1, "b", votes() | {"candidate_1": n(66), "disputed": n(1)}, picture="original")
        read_by(c, e.versions[0], 1, "b", votes() | {"total": Value("?", None, "unreadable")}, picture="original")
    assert e.ask() == 2
    assert [set(tasks(v)) for v in e.versions] == [{"total"}, {"candidate_1"}, set()]
    people(e.versions[1], "candidate_1", n(60))
    assert e.ask() == 0, "a number that people settled is not asked about again"


def test_never_more_open_than_the_setting_allows() -> None:
    e = Election(5, forms=5, room=2 * VOTE_FIELDS + 3)
    assert [e.ask(), e.ask()] == [2 * VOTE_FIELDS, 0]
    confirm(e.ranked()[0])
    assert e.ask() == VOTE_FIELDS
    assert set(e.asked()) == set(e.ranked()[1:3])


def test_a_limit_below_one_form_opens_one_form_at_a_time() -> None:
    e = Election(3, forms=3, room=1)
    assert [e.ask(), e.ask()] == [VOTE_FIELDS, 0]
    confirm(e.ranked()[0])
    assert e.ask() == VOTE_FIELDS
    assert set(e.asked()) == {e.ranked()[1]}
    assert Election(1, forms=1, room=0).ask() == 0  # 0 means no checks


def test_close_races_come_before_the_rest() -> None:
    """The gap is 20 votes at each station with 200 voters. Three stations are missing, or not."""
    close = Election(4, forms=0, counted=1)
    close.trouble("candidate_1")
    close.ask()
    assert close.asked() == {close.versions[0]: {4}}
    clear = Election(3, forms=0, candidate_1=100, candidate_2=0)
    clear.trouble("candidate_1")
    clear.ask()
    assert clear.asked() == {v: {4} for v in clear.versions}, "300 votes ahead, but 600 voters are not checked"
    for v in clear.versions[:2]:
        confirm(v, candidate_1=100, candidate_2=0)
    with tx() as c:
        c.execute("UPDATE tasks SET state = 'cancelled' WHERE version_id = %s", (clear.versions[2],))
    clear.ask()
    assert clear.asked() == {clear.versions[2]: {5}}, "300 votes ahead and only 200 voters left"


def test_forms_whose_total_includes_the_rejected_votes_come_first() -> None:
    e = Election(4, forms=2, room=VOTE_FIELDS, counted=0)
    last = e.ranked()[-1]
    with tx() as c:
        for v in e.versions:
            assert settle_ai(c, v, 1, votes(**({"total": n(103), "valid": n(103)} if v == last else {})))
    e.trouble("total")
    e.ask()
    assert e.asked() == {last: {2}}


def test_a_race_with_one_candidate_is_never_close() -> None:
    e = Election(1, forms=0, counted=0)
    with tx() as c:
        c.execute("ALTER TABLE candidates DISABLE TRIGGER USER")
        c.execute("DELETE FROM candidates WHERE seat_id = %s AND ballot_order = 2", (e.seat,))
        c.execute("ALTER TABLE candidates ENABLE TRIGGER USER")
        good = {f: x for f, x in votes(candidate_1=n(100)).items() if f != "candidate_2"}
        assert settle_ai(c, e.versions[0], 1, good)
    e.trouble("candidate_1")
    e.ask()
    assert e.asked() == {e.versions[0]: {5}}


def test_checks_wait_behind_doubts_and_marks() -> None:
    e = Election(2, forms=2)
    ask(e.versions[0], "rejected")
    e.ask()
    order = {f: t["priority"] for f, t in tasks(e.versions[0]).items()}
    assert order.pop("rejected") == 2 and set(order.values()) == {3}
    ask(e.versions[1], "total", "derived_mismatch")
    assert tasks(e.versions[1])["total"]["priority"] == 2
    assert sampling.PRIORITY["rest"] < 6 and settle.PRIORITY["doubt"] == 1


def test_the_same_answer_makes_a_number_checked_and_changes_nothing_else() -> None:
    e = Election(1, forms=1)
    [v] = e.versions
    e.ask()
    assert (version(v)["votes_status"], tally(e)) == ("ai_agreed", 60)
    confirm(v)
    with tx() as c:
        found = c.execute("SELECT field, settled_by::text, answers_needed FROM field_results WHERE version_id = %s", (v,)).fetchall()
        [form] = c.execute(f"SELECT {CONFIRMED} AS confirmed FROM form_versions v JOIN forms f ON f.id = v.form_id WHERE v.id = %s", (v,))
    assert {r["field"] for r in found if (r["settled_by"], r["answers_needed"]) == ("people", 3)} == CHECKED
    assert form["confirmed"], "without the objected and disputed votes, which nobody was asked about"
    assert (version(v)["votes_status"], tally(e), e.ask()) == ("people_confirmed", 60, 0)


def test_a_different_answer_waits_until_the_whole_form_is_settled() -> None:
    e = Election(1, forms=1)
    [v] = e.versions
    e.ask()
    people(v, "candidate_1", n(50))
    assert (version(v)["votes_status"], tally(e)) == ("under_review", 60)
    people(v, "candidate_2", n(50))
    assert tally(e) == 50


def test_nobody_is_told_that_it_is_a_check() -> None:
    e = Election(1, forms=1)
    [v] = e.versions
    e.ask()
    with tx() as c:
        helper = one(c, "INSERT INTO helpers (cookie_sha) VALUES (%s) RETURNING id", v)["id"]
        claim = one(c, """INSERT INTO claims (task_id, helper_id, expires_at) VALUES (%s, %s, now() + interval '1 hour')
            RETURNING id""", tasks(v)["candidate_1"]["id"], helper)["id"]  # fmt: skip
        told = json.dumps(handout.show(c, claim), default=str)
        public = json.dumps([r["detail"] for r in c.execute(
            "SELECT detail FROM audit_log WHERE action = 'check_opened' AND detail->>'version_id' = %s", (v,))])  # fmt: skip
    assert not [word for word in ("audit", "sample", "random", "priority", '"60"', " 60") if word in told + public]


def test_only_numbers_that_no_person_settled_are_asked_about() -> None:
    e = Election(3, forms=3)
    first, second, third = e.versions
    ask(first, "rejected")
    people(first, "rejected", n(3))
    ask(second, "whole_form", "report", "whole_form")
    with tx() as c:
        settle.reprocess(c, third, "r")
    e.ask()
    assert set(tasks(first)) == CHECKED - {"rejected"}
    assert set(tasks(second)) == {"whole_form"} and tasks(third) == {}


def test_blank_candidates_are_checked_and_doubts_about_the_rest_still_asked() -> None:
    e = Election(1, forms=1, counted=0)
    [v] = e.versions
    with tx() as c:
        c.execute("UPDATE form_versions SET prep = '{\"empty_boxes\": [\"candidate_2\", \"disputed\"]}' WHERE id = %s", (v,))
        assert settle_ai(c, v, 1, votes(candidate_1=n(100), candidate_2=BLANK, disputed=BLANK))
    report(v, "disputed")
    e.ask()
    assert set(tasks(v)) == CHECKED | {"disputed"}
    assert tasks(v)["disputed"]["reason"] == "report"


def test_a_new_reading_drops_the_checks_and_gets_its_own() -> None:
    e = Election(1, forms=1)
    [v] = e.versions
    e.ask()
    report(v, "total")
    with tx() as c:
        settle.reprocess(c, v, "bad crop")
    assert set(tasks(v)) == {"total"}, "a mark is still waiting for its answer"
    with tx() as c:
        assert settle_ai(c, v, 2, votes())
    assert e.ask() == VOTE_FIELDS - 1


def test_the_periodic_job_promises_asks_and_reveals() -> None:
    e = Election(1, forms=1)
    sampling.check_counted_forms(0)
    assert e.asked()
    with tx() as c:
        c.execute("UPDATE elections SET status = 'closed' WHERE id = %s", (e.election,))
    sampling.check_counted_forms(0)
    with tx() as c:
        assert one(c, "SELECT revealed_at FROM sampling WHERE election_id = %s", e.election)["revealed_at"]


def test_a_reviewer_decides_when_people_name_a_number_no_ai_saw() -> None:
    e = Election(1, forms=1)
    [v] = e.versions
    e.ask()
    task = tasks(v)["rejected"]["id"]
    with tx() as c:
        assert settle.ai_saw(c, task, cells({"rejected": n(9)})) is False
        c.execute("UPDATE tasks SET state = 'reviewer' WHERE id = %s", (task,))
    reviewer(v, "rejected", n(9))
    confirm(v)
    assert e.rate()["numbers_wrong"] == 1
