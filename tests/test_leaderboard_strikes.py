"""Names that staff strike off the volunteer leaderboard, and starting again from zero."""
import json
import re
from concurrent.futures import ThreadPoolExecutor

import pytest
from board_kit import board, code, empty_board, hour_passes, join, name_id, strike
from crowd_kit import Phone, ask, clean, form, known_items, move, one, result, sql, state
from staff_kit import Person

from app import tasks
from app.db import tx

__all__ = ["clean", "empty_board"]


def test_only_staff_can_strike_and_only_an_admin_can_undo() -> None:
    p, reviewer = Phone(), Person()
    join(p, "Rude Word")
    path = f"/moderation/names/{name_id('Rude Word')}"
    body = {"reason": "abusive"}
    assert p.web.get("/moderation/names").status_code == p.web.post(f"{path}/strike", json=body).status_code == 401
    assert reviewer.web.post(f"{path}/strike", json={"reason": "I just do not like it"}).status_code == 422
    assert reviewer.web.post(f"{path}/strike", json=body).json() == {"struck": True, "reset": False}
    assert board(p)["top"] == []  # at once
    assert p.web.post(f"{path}/undo", json={"reason": "a mistake"}).status_code == 401
    assert reviewer.web.post(f"{path}/undo", json={"reason": "a mistake"}).status_code == 403
    assert code(p, "Rude Word") == (422, "name_not_allowed")
    assert Person("admin").web.post(f"{path}/undo", json={"reason": "a mistake"}).json() == {"undone": True, "progress_stays_reset": False}
    assert join(p, "Rude Word") == 204


def test_a_struck_name_does_not_come_back_and_is_not_in_the_public_log() -> None:
    p, q, reviewer = Phone(), Phone(), Person()
    join(p, "Rude Word")
    before = one("SELECT max(seq) FROM audit_log")
    strike("Rude Word", reset=True, person=reviewer)
    for name in ("rude word", "RUDEWORD", "Rud3 W0rd", "R\u00fcde W\u00f6rd", "Rude  Word"):
        assert code(q, name) == (422, "name_not_allowed"), name
    rows = sql("SELECT actor, action, detail - 'salt' AS detail FROM audit_log WHERE seq > %s", before)
    assert rows == [{"actor": "reviewer", "action": "leaderboard_name_struck", "detail": {"reason": "abusive", "progress_reset": True}}]


def test_reports_count_once_for_each_network_and_remove_nothing() -> None:
    p = Phone()
    join(p, "Aaa First")
    join(Phone(), "Zzz Reported")
    bad = name_id("Zzz Reported")
    for ip in ("10.240.0.1", "10.240.0.1", "10.240.0.2"):
        assert Phone(ip).web.post(f"/leaders/{bad}/report").json() == {"received": True}
    assert Phone().web.post("/leaders/nam_none/report").json() == {"received": True}
    seen = Person().web.get("/moderation/names").json()
    assert [(r["name"], r["reports"]) for r in seen["names"]] == [("Zzz Reported", 2), ("Aaa First", 0)]
    assert set(seen["names"][0]) == {"id", "name", "reports", "first_reported_at"}
    assert not re.search(r"hlp_|clm_|tsk_|ver_|frm_|ses_", json.dumps(seen))
    assert len(board(p)["top"]) == 2


def test_after_three_struck_names_there_is_no_fourth() -> None:
    p = Phone()
    for name in ("Bad One", "Bad Two", "Bad Three"):
        assert board(p)["can_choose_name"] and join(p, name) == 204
        strike(name)
    assert code(p, "Good Name") == (403, "no_more_names") and not board(p)["can_choose_name"]
    ask(form())
    assert p.next()  # it can still help


def test_a_reset_starts_at_the_next_request_and_is_told_once() -> None:
    v = form()
    t = ask(v)
    p = Phone()
    p.do("45")
    join(p, "Rude Word")
    hour_passes()
    assert board(p)["you"]["count"] == 1
    strike("Rude Word", reset=True)
    assert one("SELECT trusted FROM helpers WHERE id = %s", p.id)  # the public log and the open answers never change together
    told = p.web.post("/helpers", json={}).json()
    assert told == {"started": True, "notice": {"name_removed": True, "progress_reset": True}}
    assert "notice" not in p.web.post("/helpers", json={}).json() and "notice" not in board(p)
    assert sql("SELECT trusted, known_right, known_wrong FROM helpers WHERE id = %s", p.id) == [{"trusted": False, "known_right": 0, "known_wrong": 0}]
    assert join(p, "Good Name") == 204
    assert board(p)["you"]["count"] == 0
    assert one("SELECT count(*) FROM counted_answers WHERE task_id = %s", t) == 0


def test_the_first_answer_after_a_reset_does_not_count() -> None:
    v = form()
    t = ask(v)
    phones = [Phone() for _ in range(3)]
    for p in phones[:2]:
        p.do("999")
    claim = phones[2].next()
    join(phones[2], "Rude Word")
    strike("Rude Word", reset=True)
    assert phones[2].answer(claim, "999").json() == {"received": True}
    assert (result(v), state(t)) == (None, "open")


def test_a_reset_phone_cannot_answer_the_same_number_twice_and_settled_numbers_stay() -> None:
    settled, waiting = form(), form()
    ask(settled)
    p = Phone()
    p.do("45")
    for _ in range(2):
        Phone().do("45")
    t = ask(waiting)
    p.do("45")
    join(p, "Rude Word")
    strike("Rude Word", reset=True)
    board(p)
    kept = result(settled)
    assert kept and kept["value"] == 45
    sql("UPDATE helpers SET trusted = true, known_right = 5 WHERE id = %s", p.id)  # it passed the known items again
    for ip in ("10.241.0.1", "10.242.0.1"):
        move(p, ip)
        assert p.next() is None
    Phone().do("45")
    Phone().do("45")
    assert (result(waiting), state(t)) == (None, "open")


def test_after_a_reset_the_known_items_start_again(monkeypatch: pytest.MonkeyPatch) -> None:
    known_items(12)
    p = Phone(trusted=False)
    for _ in range(5):
        p.do("7")
    assert one("SELECT trusted FROM helpers WHERE id = %s", p.id)
    join(p, "Rude Word")
    strike("Rude Word", reset=True)
    ask(form())
    for n in range(5):
        with tx() as c:
            assert not tasks.trusted(c, sql("SELECT * FROM helpers WHERE id = %s", p.id)[0]) or n == 0
        p.do("7")
        assert one("SELECT trusted FROM helpers WHERE id = %s", p.id) == (n == 4)


def test_a_reset_or_a_new_name_does_not_lift_a_block() -> None:
    p = Phone()
    join(p, "Rude Word")
    sql("UPDATE helpers SET suspended = true WHERE id = %s", p.id)
    strike("Rude Word", reset=True)
    board(p)
    assert one("SELECT suspended FROM helpers WHERE id = %s", p.id)


def test_a_name_struck_by_two_people_at_once_is_one_strike() -> None:
    join(Phone(), "Rude Word")
    path, staff = f"/moderation/names/{name_id('Rude Word')}/strike", [Person(), Person()]
    with ThreadPoolExecutor(2) as pool:
        codes = sorted(pool.map(lambda s: s.web.post(path, json={"reason": "other"}).status_code, staff))
    assert codes == [200, 404] and one("SELECT count(*) FROM leaderboard_strikes") == 1
