"""What only an admin can do."""
import json
from typing import Any

import pytest
from crowd_kit import SITE, Phone, ask, clean, form, one, settled_form, sql
from fastapi.testclient import TestClient
from py_vapid import Vapid
from staff_kit import Person
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url

from app.config import settings
from app.main import app

__all__ = ["clean"]


def test_admin_routes_need_an_admin() -> None:
    reviewer, nobody = Person(), TestClient(app, base_url=SITE, headers={"origin": SITE})
    # Read from the app itself, so a route added later without a check fails here.
    paths = [(m, p) for p, methods in app.openapi()["paths"].items() if p.startswith("/admin/") for m in methods]
    assert len(paths) >= 14
    for method, path in paths:
        url = path.replace("{job_id}", "1").replace("{", "").replace("}", "")
        assert nobody.request(method, url).status_code == 401, path
        assert reviewer.web.request(method, url).status_code == 403, path


def test_changing_x() -> None:
    admin = Person("admin")
    plain, disputed = ask(form()), ask(form(), reason="report")

    def change(**body: Any) -> Any:
        return admin.web.patch("/admin/settings", json=body).status_code

    assert change(answers_needed={"normal": 4}) == 422  # no reason
    for x in (0, 10):
        assert change(answers_needed={"normal": x}, reason="too far") == 422
    assert change(max_answers=4, reason="lower than X") == 422
    assert change(answers_needed={"normal": 4}, reason="more careful") == 200
    assert one("SELECT answers_needed FROM tasks WHERE id = %s", plain) == 4
    assert one("SELECT answers_needed FROM tasks WHERE id = %s", disputed) == 5
    assert change(answers_needed={"close_or_disputed": 1}, reason="one is too few for a marked number") == 422
    assert change(answers_needed={"normal": 2}, reason="fewer people") == 200
    assert one("SELECT answers_needed FROM tasks WHERE id = %s", plain) == 4  # never easier
    assert one("SELECT answers_needed FROM tasks WHERE id = %s", ask(form())) == 2
    log = sql("SELECT detail FROM audit_log WHERE action = 'settings_changed' ORDER BY seq DESC LIMIT 1")[0]["detail"]
    assert (log["old"]["answers_needed"]["normal"], log["new"]["answers_needed"]["normal"], log["reason"]) == (4, 2, "fewer people")


def test_suspending_a_helper_is_silent_and_lists_what_to_recheck() -> None:
    admin, p = Person("admin"), Phone()
    v = form()
    ask(v)
    p.do()
    Phone().do()
    Phone().do()
    still_open = ask(form())
    p.do()
    ask(form())
    reply = admin.web.patch(f"/admin/people/{p.id}", json={"suspended": True, "reason": "copied answers"}).json()
    assert [r["version_id"] for r in reply["recheck"]] == [v]
    assert not one("SELECT counts FROM claims WHERE task_id = %s", still_open)
    p.do()  # the same replies as before, but it does not count
    assert not one("SELECT counts FROM claims WHERE helper_id = %s ORDER BY created_at DESC LIMIT 1", p.id)


def test_helper_sessions_and_suspects() -> None:
    admin = Person("admin")
    for _ in range(5):
        Phone("10.206.0.1", "same", trusted=False).next()
    found = admin.web.get("/admin/suspects?since=1 hour").json()["suspects"]
    network = {s["network"] for s in found if "many_cookies_one_browser" in s["signals"] and s["same_network_and_browser"] == 5}
    listed = [r for n in network for r in admin.web.get(f"/admin/sessions?network={n}").json()["sessions"]]
    assert len(listed) == 5 and listed[0]["helpers_on_network"] == 5
    assert admin.web.get("/admin/suspects?since=1 day'; --").status_code == 422
    assert admin.web.delete(f"/admin/sessions/{listed[0]['id']}?reason=many cookies").json()["suspended"]
    assert one("SELECT suspended FROM helpers WHERE id = %s", listed[0]["helper_id"])
    assert one("SELECT count(*) FROM audit_log WHERE detail::text ~ '(ses|hlp|clm|stf)_'") == 0


def test_session_pages() -> None:
    admin, p = Person("admin"), Phone()
    sql("""INSERT INTO helper_sessions (helper_id, network_sha, wide_sha, agent_sha, device, started_at)
           SELECT %s, 'paged-network', 'w', 'a', 'x', '2027-01-01' FROM generate_series(1, 150)""", p.id)
    first = admin.web.get("/admin/sessions?network=paged-netw").json()
    second = admin.web.get(f"/admin/sessions?network=paged-netw&cursor={first['next_cursor']}").json()
    ids = {s["id"] for s in first["sessions"] + second["sessions"]}
    assert (len(ids), second["next_cursor"]) == (150, None)


def make_ready(admin: Person, e: str) -> None:
    """What an admin confirms before a small election can open."""
    why, one_each = {"reason": "checked with a form"}, {"counties": 1, "constituencies": 1, "wards": 1}
    assert admin.web.post(f"/admin/elections/{e}/expected-areas", json={"areas": one_each, **why}).status_code == 200
    for s in admin.web.get(f"/admin/elections/{e}/ballot-order").json()["seats"]:
        order = {"seat_id": s["seat_id"], "list_sha256": s["list_sha256"], **why}
        assert admin.web.post(f"/admin/elections/{e}/ballot-order", json=order).json() == {"confirmed": True, "open": False}


def test_opening_an_election_needs_a_clean_setup() -> None:
    admin = Person("admin")
    sql("INSERT INTO elections (id, name, held_on) VALUES ('empty-one', 'Empty', '2027-08-10')")
    why = {"reason": "ready to go"}
    assert admin.web.post("/admin/elections/empty-one/open", json=why).json()["code"] == "setup_has_errors"
    e = one("SELECT election_id FROM forms JOIN form_versions v ON v.form_id = forms.id WHERE v.id = %s", form(opened=False))
    sql("UPDATE elections SET status = 'draft' WHERE id = %s", e)
    make_ready(admin, e)
    assert admin.web.post(f"/admin/elections/{e}/open", json=why).json() == {"status": "open", "seats_open": 1, "seats_closed": 0}
    assert admin.web.post(f"/admin/elections/{e}/open", json=why).status_code == 409
    waiting = one("""INSERT INTO setup_changes (election_id, kind, payload, sent_by)
                     VALUES (%s, 'election', '{"name": "New name", "held_on": "2027-08-10"}', 'svc') RETURNING id""", e)
    approve = {"approve": True, "reason": "checked with IEBC"}
    assert admin.web.post(f"/admin/approvals/{waiting}", json=approve).json()["state"] == "approved"
    assert one("SELECT name FROM elections WHERE id = %s", e) == "New name"
    assert admin.web.post(f"/admin/approvals/{waiting}", json=approve).status_code == 409


def test_jobs_and_accounts() -> None:
    admin, v = Person("admin"), form()
    why = {"reason": "trying again"}
    job = one("""INSERT INTO procrastinate_jobs (queue_name, task_name, args, status) VALUES ('first_pass', 'first_pass',
                 jsonb_build_object('version_id', %s::text, 'generation', 1), 'failed') RETURNING id""", v)
    assert job in [j["id"] for j in admin.web.get("/admin/overview").json()["failed_jobs"]]
    assert admin.web.post(f"/admin/jobs/{job}/retry", json=why).json() == {"version_id": v, "generation": 2}
    assert admin.web.post(f"/admin/jobs/{job}/retry", json=why).status_code == 409
    sql("INSERT INTO service_accounts (client_id, name, secret_hash, scopes) VALUES ('svc_t', 'scraper', 'x', '{}')")
    reply = admin.web.patch("/admin/service-accounts/svc_t", json={"new_secret": True, "active": False, **why}).json()
    assert reply["active"] is False and len(reply["client_secret"]) > 30
    assert one("SELECT count(*) FROM audit_log WHERE detail::text LIKE %s", f"%{reply['client_secret']}%") == 0
    assert admin.web.post("/admin/imports", json={}).status_code == 404  # only the scraper's account may upload


def test_notifications(monkeypatch: pytest.MonkeyPatch) -> None:
    p = Phone()
    keys = {"p256dh": "a", "auth": "b"}
    good = {"subscription": {"endpoint": "https://fcm.googleapis.com/fcm/send/1", "keys": keys}}
    for bad in ("https://169.254.169.254/", "http://fcm.googleapis.com/", "https://fcm.googleapis.com.evil.example/", "https://evilpush.apple.com/",
                "https://evil.example\\@fcm.googleapis.com/x", "https://fcm.googleapis.com:8443/x", "https://me:pw@fcm.googleapis.com/x",
                "https://10.0.0.1/x"):
        assert p.web.post("/notifications", json={"subscription": {"endpoint": bad, "keys": keys}}).status_code == 422, bad
    sql("DELETE FROM rate_limits")
    assert p.web.get("/notifications/key").status_code == 404
    pair = Vapid()
    pair.generate_keys()
    secret = pair.private_key.private_numbers().private_value
    monkeypatch.setattr(settings, "vapid_private_key", bytes_to_base64url(secret.to_bytes(32)))
    shown = base64url_to_bytes(p.web.get("/notifications/key").json()["public_key"])
    assert (len(shown), shown[1:33]) == (65, pair.public_key.public_numbers().x.to_bytes(32))
    assert p.web.patch("/notifications", json={"per_day": 1}).status_code == 404
    assert p.web.post("/notifications", json=good).json() == {"on": True}
    assert p.web.patch("/notifications", json={"per_day": 1}).json() == {"on": True}
    assert one("SELECT quiet FROM helpers WHERE id = %s", p.id) == {"quiet_from": "22:00:00", "quiet_to": "07:00:00", "per_day": 1, "nights": False}
    assert p.web.patch("/notifications", json={"nights": True}).status_code == 200
    assert one("SELECT quiet->>'nights' FROM helpers WHERE id = %s", p.id) == "true"
    assert p.web.delete("/notifications").status_code == 204
    assert one("SELECT push FROM helpers WHERE id = %s", p.id) is None


def test_an_approved_register_change_checks_the_form_again() -> None:
    v, admin = settled_form("reviewer"), Person("admin")
    row = sql("""SELECT s.election_id, s.code, s.centre_code, s.centre_name, s.stream, w.code AS ward_code FROM stations s
                 JOIN areas w ON w.id = s.ward_id JOIN forms f ON f.station_id = s.id WHERE f.current_version_id = %s""", v)[0]
    e = row.pop("election_id")

    def approve(voters: int) -> None:
        change = one("INSERT INTO setup_changes (election_id, kind, payload, sent_by) VALUES (%s, 'polling-stations', %s, 'svc') RETURNING id",
                     e, json.dumps([{**row, "registered_voters": voters}]))
        reply = admin.web.post(f"/admin/approvals/{change}", json={"approve": True, "reason": "checked with IEBC"})
        assert reply.json()["state"] == "approved", reply.text

    approve(500)
    assert one("SELECT votes_status::text FROM form_versions WHERE id = %s", v) == "people_confirmed"  # nothing changed
    approve(100)  # now there are more votes than voters
    assert one("SELECT votes_status::text FROM form_versions WHERE id = %s", v) not in ("ai_agreed", "people_confirmed")
    assert sql("SELECT kind, state::text FROM tasks WHERE version_id = %s AND state = 'reviewer'", v) == [{"kind": "whole_form", "state": "reviewer"}]


def test_an_admin_can_restart_only_a_stuck_form() -> None:
    admin, reviewer, v, why = Person("admin"), Person(), form(), {"reason": "the worker died"}
    url = f"/admin/versions/{v}/restart"
    assert reviewer.web.post(url, json=why).status_code == 403
    assert admin.web.post(url, json=why).json()["code"] == "not_stuck"  # it has only just arrived
    sql("UPDATE form_versions SET created_at = now() - interval '1 hour' WHERE id = %s", v)
    assert admin.web.post(url, json={}).status_code == 422
    t = ask(v)
    assert admin.web.post(url, json=why).json()["code"] == "not_stuck"  # people are working on it
    sql("UPDATE tasks SET state = 'cancelled' WHERE id = %s", t)
    assert v in reviewer.web.get("/staff/health").json()["forms"]["stuck_versions"]
    assert admin.web.post(url, json=why).json() == {"version_id": v, "generation": 2}
    assert sql("SELECT actor, detail->>'reason' AS why FROM audit_log WHERE action = 'form_restarted' AND detail->>'version_id' = %s", v) == [
        {"actor": "admin", "why": "the worker died"}]
    assert admin.web.post(url, json=why).json()["code"] == "not_stuck"  # its new job is waiting
    assert admin.web.post("/admin/versions/ver_none/restart", json=why).status_code == 409


def test_the_overview_says_what_is_wrong_with_a_draft() -> None:
    sql("INSERT INTO elections (id, name, held_on) VALUES ('people-draft', 'Empty', '2000-01-01')")
    draft = Person("admin").web.get("/admin/overview").json()["drafts"][0]
    assert (draft["id"], draft["name"], draft["status"]) == ("people-draft", "Empty", "draft")
    assert draft["problem_count"] == len(draft["problems"]) and draft["problems"][0]["code"] == "nothing_loaded"
    assert "stations" in draft["problems"][0]["what"]
