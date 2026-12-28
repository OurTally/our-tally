"""What reviewers and admins must not be able to do, by accident or on purpose."""
import pytest
from crowd_kit import Phone, ask, clean, one, result, settled_form, sql, state
from staff_kit import Person

__all__ = ["clean"]
WHY = {"reason": "looked at it closely"}


def failed_job(version: str) -> int:
    return int(one("""INSERT INTO procrastinate_jobs (queue_name, task_name, args, status) VALUES ('second_pass', 'second_pass',
                      jsonb_build_object('version_id', %s::text, 'generation', 1), 'failed') RETURNING id""", version))


def test_a_retry_keeps_the_votes_of_a_counted_form() -> None:
    admin, v = Person("admin"), settled_form()
    job = failed_job(v)
    assert admin.web.post(f"/admin/jobs/{job}/retry", json=WHY).json() == {"version_id": v, "generation": 1}
    assert (result(v, "candidate_2") or {})["value"] == 200
    assert sql("SELECT queue_name::text AS q FROM procrastinate_jobs WHERE status = 'todo' AND args->>'version_id' = %s", v) == [{"q": "second_pass"}]
    assert one("SELECT actor FROM audit_log WHERE action = 'job_retried' AND detail->>'version_id' = %s", v) == "admin"
    assert admin.web.post(f"/admin/jobs/{job}/retry", json=WHY).status_code == 404


def test_numbers_of_a_suspended_volunteer_are_checked_again() -> None:
    admin, v = Person("admin"), settled_form()
    t = ask(v)
    phones = [Phone() for _ in range(3)]
    for p in phones:
        p.do("30")
    assert state(t) == "agreed"
    reply = admin.web.patch(f"/admin/people/{phones[0].id}", json={"suspended": True, **WHY}).json()
    assert [(r["version_id"], r["opened"]) for r in reply["recheck"]] == [(v, True)]
    assert sql("SELECT state::text, reason FROM tasks WHERE version_id = %s AND id <> %s", v, t) == [{"state": "open", "reason": "doubt"}]
    assert (result(v) or {})["value"] == 30  # still counted
    assert one("SELECT votes_status::text FROM form_versions WHERE id = %s", v) == "under_review"


def test_numbers_of_a_suspended_reviewer_are_checked_again() -> None:
    admin, reviewer, v = Person("admin"), Person(), settled_form()
    t = ask(v)
    sql("UPDATE tasks SET state = 'reviewer' WHERE id = %s", t)
    assert reviewer.web.post("/reviews/next").json() == {"id": t}
    assert reviewer.decide(t, mark="written", as_written="0").json() == {"settled": True}
    reply = admin.web.patch(f"/admin/people/{reviewer.id}", json={"suspended": True, **WHY}).json()
    assert [r["opened"] for r in reply["recheck"]] == [True]
    assert result(v)


def test_a_file_that_a_suspended_reviewer_threw_out_comes_back() -> None:
    admin, reviewer, v = Person("admin"), Person(), settled_form()
    t = ask(v, "whole_form", "whole_form")
    sql("UPDATE tasks SET state = 'reviewer' WHERE id = %s", t)
    assert reviewer.web.post("/reviews/next").json() == {"id": t}
    assert reviewer.decide(t, not_usable=True).json() == {"settled": True}
    current = "SELECT count(*) FROM forms WHERE current_version_id = %s"
    assert one(current, v) == 0
    assert admin.web.patch(f"/admin/people/{reviewer.id}", json={"suspended": True, **WHY}).status_code == 200
    assert one(current, v) == 1 and one("SELECT votes_status::text FROM form_versions WHERE id = %s", v) == "needs_people"
    assert reviewer.id not in str(sql("SELECT detail FROM audit_log WHERE detail->>'version_id' = %s", v))


@pytest.mark.parametrize("late", [False, True])
def test_nobody_reviews_what_they_answered_even_after_forgetting_the_phone(late: bool) -> None:
    reviewer, phone, v = Person(), Phone(), settled_form()
    t = ask(v)
    reviewer.web.cookies.set("helper", phone.web.cookies["helper"])
    claim = phone.next()
    if late:
        sql("UPDATE tasks SET state = 'reviewer' WHERE id = %s", t)  # the answer comes too late to count
    phone.answer(claim, "7")
    assert reviewer.web.get("/staff/health").status_code == 200
    reviewer.web.cookies.delete("helper")
    sql("UPDATE tasks SET state = 'reviewer' WHERE id = %s", t)
    assert reviewer.web.post("/reviews/next").status_code == 204
    sql("INSERT INTO review_cases (task_id, staff_id) VALUES (%s, %s)", t, reviewer.id)
    assert reviewer.decide(t, mark="written", as_written="7").json()["code"] == "your_own_report"


def test_all_reasons_are_public_once_the_case_is_closed() -> None:
    v = settled_form()
    t = ask(v)
    sql("UPDATE tasks SET state = 'reviewer', disputed = true WHERE id = %s", t)
    for number, text in (("9", "it looks like nine"), ("0", "it is a zero"), ("0", "clearly a zero")):
        p = Person()
        sql("INSERT INTO review_cases (task_id, staff_id) VALUES (%s, %s)", t, p.id)
        assert p.decide(t, mark="written", as_written=number, reason=text).status_code == 200
    rows = sql("SELECT detail->>'reason' AS r, detail->'agreed' AS a FROM audit_log WHERE action = 'review_reason' AND detail->>'version_id' = %s ORDER BY seq", v)
    assert [(r["r"], r["a"]) for r in rows] == [("it looks like nine", False), ("it is a zero", True), ("clearly a zero", True)]


def test_good_sign_ins_are_not_failed_tries() -> None:
    p = Person()
    assert [p.sign_in().status_code for _ in range(8)] == [201] * 8
    assert [p.sign_in(origin="https://evil.example").status_code for _ in range(6)][-1] == 429


def test_admin_refusals() -> None:
    admin = Person("admin")
    assert admin.web.delete("/admin/sessions/ses_x", params={"reason": "          "}).status_code == 422
    before = one("SELECT count(*) FROM audit_log WHERE action = 'sessions_viewed'")
    assert admin.web.get("/admin/sessions", params={"cursor": "99_ses_madeup"}).json()["code"] == "wrong_cursor"
    assert one("SELECT count(*) FROM audit_log WHERE action = 'sessions_viewed'") == before + 1
    changed = admin.web.patch("/admin/settings", json={"ai_daily_limit_usd": 12.5, **WHY}).json()
    assert changed["ai_daily_limit_usd"] == 12.5
    sql("""INSERT INTO settings (key, value) VALUES ('ai_paused', jsonb_build_object('why', 'daily_limit', 'until', now() + interval '1 hour'))
           ON CONFLICT (key) DO UPDATE SET value = excluded.value""")
    try:
        assert admin.web.post("/admin/model-calls", json={"on": True, **WHY}).json()["paused"]["why"] == "daily_limit"
    finally:
        sql("DELETE FROM settings WHERE key = 'ai_paused'")
        sql("UPDATE settings SET value = '25' WHERE key = 'ai_daily_limit_usd'")


def test_an_admin_can_start_and_end_maintenance() -> None:
    admin, phone = Person("admin"), Phone()
    try:
        assert admin.web.patch("/admin/settings", json={"maintenance_on": True, **WHY}).json()["maintenance_on"] is True
        assert phone.web.post("/tasks/next").status_code == 503
        assert admin.sign_in().status_code == 201
        assert admin.web.patch("/admin/settings", json={"maintenance_on": False, **WHY}).json()["maintenance_on"] is False
        assert phone.web.post("/tasks/next").status_code == 204
    finally:
        sql("UPDATE settings SET value = 'false' WHERE key = 'maintenance_on'")
