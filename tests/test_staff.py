"""Signing in, sessions and reviews."""
import json

import pytest
from crowd_kit import SITE, Phone, ask, clean, form, one, report, result, sql, state
from staff_kit import Person
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url

from app import passkeys
from app.auth import sha
from app.db import Row
from app.routes import staff

__all__ = ["clean"]


def test_passkey_sign_in() -> None:
    p = Person()
    again = p.web.post("/staff/passkey", json={"invite": p.invite, "credential": p.credential})
    assert again.status_code == 401  # an invite works once
    assert p.web.delete("/staff/session").status_code == 204
    assert p.web.post("/reviews/next").status_code == 401
    assert p.sign_in(origin="https://evil.example").status_code == 401
    options = p.web.post("/staff/session/options").json()
    credential = p.passkey.get(options)
    assert p.web.post("/staff/session", json={"credential": credential}).status_code == 201
    assert p.web.post("/staff/session", json={"credential": credential}).status_code == 401  # replayed
    made_up = {**options, "challenge": bytes_to_base64url(base64url_to_bytes(options["challenge"])[:-1] + b"x")}
    assert p.web.post("/staff/session", json={"credential": p.passkey.get(made_up)}).status_code == 401
    assert p.web.post("/staff/session", json={"credential": {"id": "x"}}).status_code == 401


def test_sign_in_waits_after_five_failed_tries() -> None:
    p = Person()
    codes = [p.sign_in(origin="https://evil.example").status_code for _ in range(6)]
    assert codes == [401] * 5 + [429]
    assert p.sign_in().status_code == 429


def test_sessions_can_be_seen_and_ended() -> None:
    p, admin = Person(), Person("admin")
    assert p.sign_in().status_code == 201
    mine = p.web.get("/staff/sessions").json()["sessions"]
    assert len(mine) == 2 and sum(s["this_one"] for s in mine) == 1
    other = next(s["id"] for s in mine if not s["this_one"])
    assert admin.web.delete(f"/staff/sessions/{other}").status_code == 404
    assert p.web.delete(f"/staff/sessions/{other}").status_code == 204
    this = next(s["id"] for s in mine if s["this_one"])
    seen = admin.web.get("/admin/sessions?kind=staff").json()["sessions"]
    assert this in [s["id"] for s in seen]
    assert not {"token_sha", "network_sha"} & seen[0].keys()
    assert admin.web.delete(f"/admin/sessions/{this}?reason=lost laptop").json() == {"ended": True}
    assert p.web.get("/staff/sessions").status_code == 401


def test_a_reviewer_settles_what_people_could_not() -> None:
    v = form()
    t = ask(v)
    sql("UPDATE tasks SET state = 'reviewer' WHERE id = %s", t)
    p, other = Person(), Person()
    assert p.web.get(f"/reviews/{t}").status_code == 404  # not claimed yet, so not theirs
    assert p.web.post("/reviews/next").json() == p.web.post("/reviews/next").json() == {"id": t}
    assert other.web.post("/reviews/next").status_code == 204
    assert other.decide(t, mark="written", as_written="45").status_code == 404
    assert p.web.get(f"/reviews/{t}/form").content.startswith(b"form ")
    assert p.decide(t, not_usable=True, reason="x").status_code == 422
    assert p.decide(t, mark="written", as_written="45").json() == {"settled": True}
    r = result(v)
    assert r and (r["value"], r["settled_by"], state(t)) == (45, "reviewer", "resolved")
    assert p.decide(t, mark="written", as_written="46").status_code == 409


def test_a_reviewer_never_gets_a_case_they_worked_on_as_a_helper() -> None:
    t = ask(form())
    helper, p = Phone(), Person()
    helper.do()
    sql("UPDATE tasks SET state = 'reviewer' WHERE id = %s", t)
    p.web.cookies.set("helper", helper.web.cookies["helper"])
    assert p.web.post("/reviews/next").status_code == 204
    assert Person().web.post("/reviews/next").json() == {"id": t}


@pytest.mark.parametrize("ended", [False, True])
def test_forgetting_the_phone_does_not_let_a_reviewer_decide_on_their_own_answer(ended: bool) -> None:
    t = ask(form())
    helper, p = Phone(), Person()
    helper.do()
    helper.web.cookies.set("staff", p.web.cookies["staff"])  # one browser, and no staff page was opened since the answer
    if ended:
        sql("UPDATE staff_sessions SET ended_at = now() WHERE token_sha = %s", sha(p.web.cookies["staff"]))
    assert helper.web.delete("/helpers/me").status_code == 204
    sql("UPDATE tasks SET state = 'reviewer' WHERE id = %s", t)
    assert p.sign_in().status_code == 201
    assert p.web.post("/reviews/next").status_code == 204
    assert Person().web.post("/reviews/next").json() == {"id": t}


def test_disputed_cases_need_two_matching_reviewers_and_not_usable_removes_the_form() -> None:
    v = form()
    t = ask(v, "whole_form", "whole_form", "report")
    report(v, t, "wrong_form", "whole_form", "<b>hi")
    sql("""UPDATE tasks SET state = 'reviewer', ai_recheck = '{"total": {"as_written": "5", "value": 5, "mark": "written"}}'
           WHERE id = %s""", t)
    a, b = Person(), Person()
    for p in (a, b):
        assert p.web.post("/reviews/next").json() == {"id": t}
    case = a.web.get(f"/reviews/{t}").json()
    assert case["notes"] == [{"problem": "wrong_form", "field": "whole_form", "note": "<b>hi"}]
    assert case["ai_recheck"]["total"]["value"] == 5
    assert a.decide(t, not_usable=True, mark="blank").status_code == 422
    assert a.decide(t, not_usable=True).json() == {"settled": False}
    form_id = one("SELECT form_id FROM form_versions WHERE id = %s", v)
    assert one("SELECT current_version_id FROM forms WHERE id = %s", form_id) == v
    assert b.decide(t, not_usable=True).json() == {"settled": True}
    assert one("SELECT current_version_id FROM forms WHERE id = %s", form_id) is None


def test_reviewers_who_disagree_bring_in_another_and_abandoned_cases_move_on() -> None:
    t = ask(form(), reason="report")
    sql("UPDATE tasks SET state = 'reviewer' WHERE id = %s", t)
    a, b, c, d = Person(), Person(), Person(), Person()
    a.web.post("/reviews/next")
    b.web.post("/reviews/next")
    a.decide(t, mark="written", as_written="1")
    assert b.decide(t, mark="written", as_written="2").json() == {"settled": False}
    assert c.web.post("/reviews/next").json() == {"id": t}
    assert d.web.post("/reviews/next").status_code == 204
    sql("UPDATE review_cases SET claimed_at = now() - interval '2 hours' WHERE staff_id = %s", c.id)
    assert d.web.post("/reviews/next").json() == {"id": t}
    assert d.decide(t, mark="written", as_written="2").json() == {"settled": True}


@pytest.mark.parametrize("kind,field", [("station", "station"), ("whole_form", "whole_form"), ("number", "candidate_1")])
def test_no_mark_gets_stuck(kind: str, field: str) -> None:
    """A mark people cannot settle reaches a reviewer, who can always close it."""
    admin, first, second = Person("admin"), Person(), Person()
    v = form()
    t = ask(v, kind, field, "report")
    report(v, t, "other", field)
    marks = admin.web.get("/admin/overview").json()["marks"]
    assert (marks["checking"], marks["with_reviewer"]) == ((0, 1) if kind == "station" else (1, 0)) and marks["oldest"]
    for n in range(9):
        if state(t) != "open":
            break
        p = Phone()
        claim = p.next()
        typed = {"mark": "written", "as_written": str(n)}
        body = {"fields": {f["field"]: typed for f in claim["fields"]}} if kind == "whole_form" else typed
        assert p.web.post(f"/claims/{claim['claim_id']}/answer", json=body).status_code == 200
    assert state(t) == "reviewer"
    assert admin.web.get("/admin/overview").json()["marks"]["with_reviewer"] == 1
    for person in (first, second):
        assert person.web.post("/reviews/next").json() == {"id": t}
        assert person.decide(t, not_usable=True).status_code == 200
    assert state(t) == "resolved"
    assert admin.web.get("/admin/overview").json()["marks"]["with_reviewer"] == 0


def test_a_mark_that_people_confirm_clears_under_review() -> None:
    v = form()
    ask(v)
    for _ in range(3):
        Phone().do()
    t = ask(v, reason="report")
    before = result(v)
    assert before and before["under_review"] and before["value"] == 45  # still counted
    for _ in range(5):
        Phone().do()
    after = result(v)
    assert after and not after["under_review"] and after["value"] == 45 and state(t) == "agreed"
    assert one("SELECT count(*) FROM corrections WHERE version_id = %s", v) == 0


def test_a_passkey_challenge_works_once_and_only_for_its_purpose() -> None:
    def reply(challenge: bytes) -> Row:
        client = json.dumps({"type": "webauthn.get", "origin": SITE, "challenge": bytes_to_base64url(challenge)}).encode()
        return {"response": {"clientDataJSON": bytes_to_base64url(client)}}

    made = passkeys.new_challenge("invite-a")
    for purpose in ("invite-b", passkeys.SIGN_IN):
        with pytest.raises(ValueError, match="challenge"):
            passkeys.use_challenge(reply(made), purpose)
    assert passkeys.use_challenge(reply(made), "invite-a") == made
    with pytest.raises(ValueError, match="challenge"):
        passkeys.use_challenge(reply(made), "invite-a")


def test_a_reviewer_who_marked_the_form_after_getting_it_cannot_decide() -> None:
    v, p = form(), Person()
    t = ask(v)
    sql("UPDATE tasks SET state = 'reviewer' WHERE id = %s", t)
    assert p.web.post("/reviews/next").json() == {"id": t}
    assert p.web.post("/reports", json={"version_id": v, "problem": "bad_photo"}).status_code == 200
    assert p.decide(t, mark="written", as_written="45").json()["code"] == "your_own_report"
    p.web.post("/reviews/next")
    assert one("SELECT count(*) FROM review_cases WHERE task_id = %s", t) == 0


def test_an_invite_never_changes_a_role() -> None:
    p = Person()
    handle = one("SELECT handle FROM staff WHERE id = %s", p.id)
    with pytest.raises(ValueError, match="another role"):
        staff.invite(handle, "admin")
    staff.invite(handle, "reviewer")
    assert one("SELECT role::text FROM staff WHERE id = %s", p.id) == "reviewer"
