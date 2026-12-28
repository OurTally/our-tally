"""Volunteers agreeing on a number, attacked through the real API and database."""
from concurrent.futures import ThreadPoolExecutor

from crowd_kit import Phone, ask, clean, form, move, one, result, sql, state

__all__ = ["clean"]


def test_x_people_agree_and_the_number_is_settled() -> None:
    v = form()
    t = ask(v)
    for text in ("45", "———045", "0 45"):
        assert result(v) is None
        Phone().do(text)
    r = result(v)
    assert r and (r["value"], r["settled_by"], r["answers_needed"], state(t)) == (45, "people", 3, "agreed")
    assert one("SELECT result->'candidate_1'->>'mark' FROM tasks WHERE id = %s", t) == "written"


def test_blank_and_zero_are_different_answers() -> None:
    v = form()
    ask(v)
    Phone().do("", "blank")
    Phone().do("000")
    for _ in range(3):
        Phone().do("", "blank")
    r = result(v)
    assert r and (r["mark"], r["value"], r["answers_needed"]) == ("blank", None, 4)


def test_exactly_x_people_are_asked_first() -> None:
    t = ask(form())
    phones = [Phone() for _ in range(6)]
    with ThreadPoolExecutor(6) as pool:
        got = [g for g in pool.map(Phone.next, phones) if g]
    assert len(got) == 3
    assert one("SELECT count(*) FROM claims WHERE task_id = %s", t) == 3


def test_disagreement_asks_more_people_then_a_reviewer() -> None:
    v = form()
    t = ask(v)
    Phone().do("45")
    Phone().do("46")
    assert one("SELECT answers_needed FROM tasks WHERE id = %s", t) == 4
    for text in ("47", "48", "49", "50", "51", "52", "53"):
        if state(t) == "open":
            Phone().do(text)
    assert state(t) == "reviewer"
    assert result(v) is None


def test_malicious_people_need_the_raised_x() -> None:
    v = form()
    ask(v)
    Phone().do("45")  # one honest answer
    for _ in range(3):  # X was 3, but the disagreement made it 4
        Phone().do("999")
    assert result(v) is None
    Phone().do("45")
    assert result(v) is None


def test_the_last_answers_at_the_same_moment_settle_once() -> None:
    v = form()
    ask(v)
    work = [(p, p.next()) for p in (Phone(), Phone(), Phone())]
    with ThreadPoolExecutor(3) as pool:
        assert [r.status_code for r in pool.map(lambda w: w[0].answer(w[1]), work)] == [200] * 3
    assert one("SELECT count(*) FROM audit_log WHERE action = 'settled' AND detail->>'version_id' = %s", v) == 1
    assert result(v)


def test_whole_form_settles_every_field() -> None:
    v = form()
    t = ask(v, "whole_form", "whole_form")
    values = {"candidate_1": 10, "candidate_2": 20, "total": 30, "registered": 500, "rejected": 1, "objected": 0, "disputed": 0, "valid": 30}
    fields = {f: {"mark": "written", "as_written": str(x)} for f, x in values.items()}
    for _ in range(3):
        p = Phone()
        claim = p.next()
        assert [f["field"] for f in claim["fields"]] == list(values)
        short = p.web.post(f"/claims/{claim['claim_id']}/answer", json={"fields": {"total": fields["total"]}})
        assert short.status_code == 422
        assert p.web.post(f"/claims/{claim['claim_id']}/answer", json={"fields": fields}).json() == {"received": True}
    assert state(t) == "agreed"
    assert one("SELECT votes_status::text FROM form_versions WHERE id = %s", v) == "people_confirmed"


def test_one_person_on_two_networks_cannot_settle_a_false_number() -> None:
    v = form()
    t = ask(v)
    for ip, browser in (("10.99.0.1", "ua1"), ("10.99.7.1", "ua1")):
        Phone(ip, browser).do("999")
    for ip, browser in (("10.99.0.1", "ua2"), ("10.99.7.1", "ua3"), ("10.99.0.1", "ua4")):
        assert Phone(ip, browser).next() is None  # this network has had its place
    assert (result(v), state(t)) == (None, "open")


def test_six_answers_from_one_network_take_one_place() -> None:
    v = form()
    t = ask(v)
    phones = []
    for n in range(6):  # each took the task elsewhere, and answers from the same network
        phones.append(Phone(browser=f"b{n}"))
        sql("UPDATE claims SET expires_at = now() - interval '1 second' WHERE state = 'active'")
        assert phones[-1].next()
    sql("UPDATE claims SET expires_at = now() + interval '3 minutes' WHERE task_id = %s", t)
    for p, text in zip(phones, ("999", "999", "998", "999", "997", "999"), strict=True):
        claim = p.next()
        move(p, "10.201.0.1")
        assert p.answer(claim, text).json() == {"received": True}
    assert one("SELECT count(*) FROM claims WHERE task_id = %s AND counts", t) == 6
    assert (result(v), state(t)) == (None, "open")
    assert one("SELECT answers_needed FROM tasks WHERE id = %s", t) == 3  # one person cannot disagree with themselves
    for _ in range(4):  # one person disagreed with the others, so X is 4
        assert result(v) is None
        Phone().do("45")
    r = result(v)
    assert r and (r["value"], r["answers_needed"], state(t)) == (45, 4, "agreed")


def test_someone_answering_does_not_hold_the_task_for_their_network() -> None:
    ask(form())
    first = Phone("10.202.0.1")
    first.next()
    assert Phone("10.202.0.1").next() is None
    sql("UPDATE claims SET expires_at = now() - interval '1 second' WHERE state = 'active'")
    assert Phone("10.202.0.1").next()


def test_forgetting_the_phone_does_not_give_a_second_vote() -> None:
    v = form()
    ask(v)
    for _ in range(4):
        p = Phone("10.204.0.1", "same")
        p.do("9")
        assert p.web.delete("/helpers/me").status_code == 204
        assert p.web.post("/tasks/next").status_code == 401
        assert one("SELECT count(*) FROM helper_sessions WHERE helper_id = %s", p.id) == 0
        assert one("SELECT count(*) FROM claims WHERE helper_id = %s AND answer IS NOT NULL", p.id) == 1
    Phone("10.204.0.2").do("9")
    assert result(v) is None


def test_the_same_browser_on_nearby_networks_takes_one_place() -> None:
    v = form()
    t = ask(v)
    claims = []
    for ip in ("10.120.0.1", "10.120.0.2", "10.120.0.3"):  # each took the task elsewhere, then came together
        p = Phone(browser="same browser")
        claims.append((p, p.next(), ip))
    for p, claim, ip in claims:
        move(p, ip)
        assert p.answer(claim, "999").json() == {"received": True}
    assert (result(v), one("SELECT count(*) FROM counted_answers WHERE task_id = %s", t)) == (None, 1)
    assert Phone("10.120.0.4", "same browser").next() is None
    Phone("10.120.0.5", "another browser").do("45")
    assert one("SELECT count(*) FROM counted_answers WHERE task_id = %s", t) == 2


def test_untrusted_claims_cannot_lock_a_task() -> None:
    v = form()
    t = ask(v)
    crowd = [Phone(trusted=False) for _ in range(6)]
    assert sum(p.next() is not None for p in crowd) == 1
    for _ in range(3):
        Phone().do()
    assert result(v)
    assert state(t) == "agreed"
