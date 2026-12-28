"""An admin asks for a form to be tallied again: nothing of the first time counts any more."""
from crowd_kit import clean, one, sql
from settle_kit import Place as Stations
from settle_kit import n, people, reviewer, settle_ready, tally, tasks, value, version, votes
from staff_kit import Person
from worker_kit import GOOD, ONE, STRONG, TWO, Models, Place, both_steps, clean_settings, models, place

from app import settle
from app.db import tx
from app.workers import first_pass, second_pass

__all__ = ["clean", "clean_settings", "models", "place"]
WHY = {"reason": "a digit is written over another"}


def settled(place: Stations) -> str:
    """AI was unsure of both numbers. A volunteer typed one, a reviewer the other."""
    v = place.versions[0]
    with tx() as c:
        settle_ready(c, v)
        for f in ("candidate_1", "candidate_2"):
            settle.open_task(c, v, "number", f, "doubt", generation=1)
        settle.settle_ai(c, v, 1, {f: x for f, x in votes().items() if not f.startswith("candidate_")})
    people(v, "candidate_1", n(60))
    with tx() as c:
        c.execute("UPDATE tasks SET state = 'reviewer' WHERE version_id = %s AND state = 'open'", (v,))
    reviewer(v, "candidate_2", n(40))
    return v


def test_every_answer_is_set_aside_and_stays_public() -> None:
    place, admin = Stations(), Person("admin")
    v = settled(place)
    assert tally(place) == 60
    url = f"/admin/versions/{v}/retally"
    assert admin.web.post(url, json={}).status_code == 422, "it needs a reason"
    assert admin.web.post(url, json=WHY).json() == {"version_id": v, "generation": 2}
    assert (tally(place), one("SELECT count(*) FROM field_results WHERE version_id = %s", v), tasks(v), version(v)["votes_status"]) == (
        0, 0, {}, "received")
    log = sql("SELECT actor, detail FROM audit_log WHERE action = 'form_retallied' AND detail->>'version_id' = %s", v)
    assert [(r["actor"], r["detail"]["reason"], r["detail"]["removed"]["candidate_2"]["value"]) for r in log] == [("admin", WHY["reason"], 40)]
    assert one("SELECT count(*) FROM claims k JOIN tasks t ON t.id = k.task_id WHERE t.version_id = %s AND k.answer IS NOT NULL", v) > 0
    assert admin.web.post(url, json=WHY).json()["code"] == "out_of_date", "it is being read"


def test_a_replaced_file_is_left_alone() -> None:
    place = Stations()
    v = settled(place)
    with tx() as c:
        place.publish(c, place.forms[0])
    assert Person("admin").web.post(f"/admin/versions/{v}/retally", json=WHY).status_code == 409
    assert value(v, "candidate_1") == 60


def test_the_form_may_cost_as_much_as_a_new_one(place: Place, models: Models, clean_settings: None) -> None:
    """The dear model was never heard the first time, and what that cost left no room to ask it again."""
    v = place.ready()
    models.answers = {ONE: [GOOD], TWO: [GOOD | {"candidate_2": "4"}], STRONG: [GOOD]}
    with tx() as c:
        c.execute("""INSERT INTO costs (version_id, pass, model, usd, billed_to, ok)
                     VALUES (%s, 'second_pass', 'x', 0.29, 'own provider key', true)""", (v,))
    both_steps(v)
    second_pass.step(v, 1)
    assert STRONG not in [b["model"] for b in models.asked] and version(v)["votes_status"] == "needs_people"
    with tx() as c:
        assert settle.retally(c, v, "try again") == 2
    with tx() as c:
        c.execute("UPDATE form_versions SET votes_status = 'preprocessed' WHERE id = %s", (v,))
    first_pass.step(v, 2)
    first_pass.step(v, 2)
    second_pass.step(v, 2)
    assert STRONG in [b["model"] for b in models.asked] and version(v)["votes_status"] == "ai_agreed"
