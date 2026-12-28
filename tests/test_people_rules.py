"""More rules about who and what counts."""
from typing import Any

import httpx
import pytest
from crowd_kit import SITE, Phone, ask, clean, form, known_items, mark, one, result, sql, state
from fastapi.testclient import TestClient
from staff_kit import Person

from app import upkeep
from app.config import Settings, settings
from app.db import Row
from app.main import app

__all__ = ["clean"]


def test_a_reporter_who_already_holds_the_task_does_not_count() -> None:
    v = form()
    t = ask(v)
    answers, flags = Phone(), Phone()
    held, other = answers.next(), flags.next()
    for p in (answers, flags):
        assert p.web.post("/reports", json={"version_id": v, "problem": "bad_photo"}).status_code == 200
    assert answers.answer(held).json() == {"received": True}
    flags.flag(other, "bad_photo")
    assert one("SELECT count(*) FROM claims WHERE task_id = %s AND counts", t) == 0


def test_raising_the_known_items_needed_applies_at_once() -> None:
    v = form()
    t = ask(v)
    p = Phone()
    sql("UPDATE settings SET value = '6' WHERE key = 'new_helper_known_items'")
    p.do()
    assert one("SELECT count(*) FROM claims WHERE task_id = %s AND counts", t) == 0


def test_a_marked_form_waits_for_the_ai_but_not_for_ever() -> None:
    first, second = ask(form(), reason="report"), ask(form())  # a mark can also join a task opened for a doubt
    p = Phone()
    for t in (first, second):
        mark(t)
    assert p.next() is None
    sql("UPDATE tasks SET ai_look = 'done' WHERE id = %s", first)
    assert p.next()
    sql("UPDATE reports SET at = now() - interval '11 minutes' WHERE task_id = %s", second)
    assert Phone().next()
    assert one("SELECT count(*) FROM claims WHERE task_id = %s", second) + one("SELECT count(*) FROM claims WHERE task_id = %s", first) == 2


def test_old_visits_are_forgotten_and_their_open_answers_stop_counting() -> None:
    v = form()
    t = ask(v)
    old, new = Phone(), Phone()
    old.do()
    new.do()
    sql("UPDATE helper_sessions SET last_seen_at = now() - interval '91 days' WHERE helper_id = %s", old.id)
    upkeep.forget_visits(0)
    assert one("SELECT count(*) FROM helper_sessions WHERE helper_id = %s", old.id) == 0
    assert sql("SELECT helper_id FROM claims WHERE task_id = %s AND counts", t) == [{"helper_id": new.id}]
    assert one("SELECT count(*) FROM claims WHERE task_id = %s AND answer IS NOT NULL", t) == 2
    Phone().do()
    assert result(v) is None
    Phone().do()
    assert result(v)


def test_the_public_site_does_not_start_with_local_secrets() -> None:
    good = {"local": False, "secret_key": "k" * 32, "turnstile_secret": "s", "turnstile_site_key": "p", "site_url": "https://ourtally.example"}
    Settings(_env_file=None, **good).ready_for_the_public()  # type: ignore[arg-type, call-arg]
    for name, bad in (("secret_key", "local-only"), ("turnstile_secret", ""), ("turnstile_site_key", ""), ("site_url", "http://localhost:58000")):
        with pytest.raises(ValueError, match=name.upper()):
            Settings(_env_file=None, **{**good, name: bad}).ready_for_the_public()  # type: ignore[arg-type, call-arg]


def test_each_saved_review_is_in_the_public_log_without_the_answer() -> None:
    v = form()
    t = ask(v, reason="report")
    sql("UPDATE tasks SET state = 'reviewer' WHERE id = %s", t)
    for n, settled in ((1, False), (2, True)):
        p = Person()
        sql("INSERT INTO review_cases (task_id, staff_id) VALUES (%s, %s)", t, p.id)
        assert p.decide(t, mark="written", as_written="4711").json() == {"settled": settled}
        rows = sql("SELECT detail FROM audit_log WHERE action = 'review_saved' AND detail->>'version_id' = %s", v)
        assert len(rows) == n and "4711" not in str(rows)


def test_a_mark_on_a_doubt_makes_it_disputed() -> None:
    v, a, b = form(), Person(), Person()
    t = ask(v)
    mark(t)
    admin = Person("admin")
    more = {"answers_needed": {"close_or_disputed": 6}, "reason": "close race"}
    assert admin.web.patch("/admin/settings", json=more).status_code == 200
    assert one("SELECT answers_needed FROM tasks WHERE id = %s", t) == 6
    sql("UPDATE tasks SET state = 'reviewer' WHERE id = %s", t)
    assert a.web.post("/reviews/next").json() == b.web.post("/reviews/next").json() == {"id": t}
    assert a.decide(t, mark="written", as_written="45").json() == {"settled": False}
    assert b.decide(t, mark="written", as_written="45").json() == {"settled": True}
    assert result(v)


def test_finished_job_records_do_not_pile_up() -> None:
    add = """INSERT INTO procrastinate_jobs (queue_name, task_name, args, status) VALUES ('first_pass', 'first_pass', '{}', %s) RETURNING id"""
    old_done, old_failed, new_done = one(add, "succeeded"), one(add, "failed"), one(add, "succeeded")
    for job in (old_done, old_failed, new_done):
        sql("INSERT INTO procrastinate_events (job_id, type) VALUES (%s, 'started')", job)
    sql("UPDATE procrastinate_events SET at = now() - interval '91 days' WHERE job_id = ANY(%s)", [old_done, old_failed])
    upkeep.forget_visits(0)
    left = {r["id"] for r in sql("SELECT id FROM procrastinate_jobs")}
    assert old_done not in left and {old_failed, new_done} <= left


def test_health_is_for_signed_in_staff() -> None:
    assert TestClient(app, base_url=SITE).get("/staff/health").status_code == 401
    reply = Person().web.get("/staff/health").json()
    assert reply["database"] is True and {"queues", "forms", "people", "ai"} <= reply.keys()


def test_joining_needs_the_bot_check_when_it_is_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    def join(token: str | None) -> Any:
        web = TestClient(app, base_url=SITE, headers={"origin": SITE})
        reply = web.post("/helpers", json={} if token is None else {"bot_check": token})
        assert ("helper" in web.cookies) == (reply.status_code == 201)
        return reply.json().get("code", reply.status_code)

    def cloudflare(url: str, data: Row, timeout: int) -> httpx.Response:
        if data["response"] == "down":
            raise httpx.ConnectError("down")
        return httpx.Response(200, json={"success": data == {"secret": "s", "response": "good"}})

    def site_key() -> Any:
        return TestClient(app, base_url=SITE).get("/helpers/bot-check").json()

    assert (join(None), site_key()) == (201, {"site_key": None})
    monkeypatch.setattr(settings, "turnstile_secret", "s")
    monkeypatch.setattr(settings, "turnstile_site_key", "public")
    monkeypatch.setattr(httpx, "post", cloudflare)
    assert site_key() == {"site_key": "public"}
    assert [join(t) for t in (None, "", "bad", "down", "good")] == [
        "bot_check_missing", "bot_check_missing", "bot_check_failed", "bot_check_down", 201]


@pytest.mark.parametrize("when", ["before", "after"])
def test_a_suspended_reviewer_does_not_count(when: str) -> None:
    admin, a, b, c = Person("admin"), Person(), Person(), Person()
    v = form()
    t = ask(v, reason="report")
    sql("UPDATE tasks SET state = 'reviewer' WHERE id = %s", t)
    a.web.post("/reviews/next")
    if when == "before":
        assert a.decide(t, mark="written", as_written="999").json() == {"settled": False}
    assert admin.web.patch(f"/admin/people/{a.id}", json={"suspended": True, "reason": "took bribes"}).status_code == 200
    for person, settled in ((b, False), (c, True)):
        assert person.web.post("/reviews/next").json() == {"id": t}
        assert person.decide(t, mark="written", as_written="999").json() == {"settled": settled}
    assert result(v)


def test_a_task_nobody_here_can_answer_goes_to_a_reviewer() -> None:
    sql("UPDATE helper_sessions SET last_seen_at = now() - interval '7 hours'")
    stuck, recent, fresh = ask(form()), ask(form()), ask(form())
    a, b = Phone("10.207.0.1"), Phone("10.207.0.2")
    for p in (a, b):
        for _ in range(3):
            p.do("45")
    neighbour = Phone("10.207.0.1")  # has not answered, but its network has
    assert neighbour.next() is None
    sql("UPDATE tasks SET created_at = now() - interval '8 hours' WHERE id = ANY(%s)", [stuck, recent])
    sql("UPDATE claims SET answered_at = now() - interval '7 hours' WHERE task_id = ANY(%s)", [stuck, fresh])
    newcomer = Phone()
    newcomer.web.post("/tasks/next")
    upkeep.stuck_tasks(0)
    assert state(stuck) == "open"  # the newcomer can still take it
    sql("UPDATE claims SET task_id = %s WHERE helper_id = %s", stuck, newcomer.id)
    upkeep.stuck_tasks(0)
    assert state(stuck) == "open"  # or is working on it now
    sql("UPDATE helper_sessions SET last_seen_at = now() - interval '7 hours' WHERE helper_id = %s", newcomer.id)
    upkeep.stuck_tasks(0)
    assert [state(t) for t in (stuck, recent, fresh)] == ["reviewer", "open", "open"]
    sql("UPDATE helper_sessions SET last_seen_at = now() - interval '7 hours'")
    sql("UPDATE claims SET answered_at = now() - interval '7 hours' WHERE task_id = %s", recent)
    upkeep.stuck_tasks(0)
    assert state(recent) == "open"  # nobody is here: it waits for people


def test_someone_who_fails_a_known_item_gets_more_of_them() -> None:
    known_items(25)
    v = form()
    t = ask(v)
    p = Phone(trusted=False)
    p.do("8")
    for _ in range(4):
        p.do("7")
    assert one("SELECT count(*) FROM claims WHERE task_id = %s", t) == 0
    for _ in range(5):  # 9 of 10 are right after these
        assert one("SELECT trusted FROM helpers WHERE id = %s", p.id) is False
        p.do("7")
    assert one("SELECT trusted FROM helpers WHERE id = %s", p.id) is True
    careless = Phone(trusted=False)
    for _ in range(20):
        careless.do("8")
        sql("DELETE FROM rate_limits")
    assert one("SELECT known_wrong FROM helpers WHERE id = %s", careless.id) == 20
    careless.do("8")  # then ordinary work, which does not count
    assert one("SELECT count(*) FROM claims WHERE task_id = %s AND NOT counts", t) == 1


def test_people_agreeing_on_what_no_ai_saw_goes_to_a_reviewer() -> None:
    for text, end in (("46", "agreed"), ("999", "reviewer")):
        v = form()
        t = ask(v)
        for model, value in (("a", 45), ("b", 46)):
            r = one("""INSERT INTO readings (version_id, pass, model, generation, prompt_sha, images_sha, raw)
                       VALUES (%s, 'first_pass', %s, 1, 'p', 'i', '{"picture": "prepared"}') RETURNING id""", v, model)
            sql("INSERT INTO reading_values (reading_id, field, as_written, value, mark) VALUES (%s, 'candidate_1', %s, %s, 'written')", r, str(value), value)
        for _ in range(3):
            Phone().do(text)
        assert state(t) == end
    p = Person()
    p.web.post("/reviews/next")
    assert p.web.get(f"/reviews/{t}").json()["no_ai_saw_it"] is True
    assert p.decide(t, mark="written", as_written="999").json() == {"settled": True}  # a reviewer may


def test_health_shows_who_is_helping() -> None:
    sql("UPDATE helper_sessions SET last_seen_at = now() - interval '2 hours'")
    sql("UPDATE helpers SET created_at = now() - interval '2 days'")
    for ip in ("10.208.0.1", "10.208.0.1", "10.208.0.2"):
        Phone(ip).web.post("/tasks/next")
    assert Person().web.get("/staff/health").json()["helpers"] == {"networks_last_hour": 2, "new_last_hour": 3, "new_an_hour_today": 0.1}
