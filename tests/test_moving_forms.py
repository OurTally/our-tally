"""Moving a file to the right station."""
import pytest
from crowd_kit import Phone, ask, clean, form, one, sql, state
from staff_kit import Person, code_of, form_beside, form_of, lost_file, only_open, review_station, station_beside

__all__ = ["clean"]


def test_only_a_reviewer_places_a_lost_file_on_an_empty_station() -> None:
    v = form()
    only_open(v)
    code, lost = station_beside(v, 2), lost_file()
    ask(lost, "station", "station")
    assert Phone().next() is None  # volunteers do not know the codes
    assert review_station(Person(), lost, code).json() == {"settled": True}
    assert form_of(lost) and code_of(lost) == code
    assert sql("SELECT votes_status::text AS s, generation AS g FROM form_versions WHERE id = %s", lost) == [{"s": "received", "g": 2}]
    assert one("SELECT count(*) FROM procrastinate_jobs WHERE args->>'version_id' = %s AND status = 'todo'", lost) == 1


@pytest.mark.parametrize("taken", [True, False])
def test_a_lost_file_cannot_take_a_station_that_has_a_form_or_does_not_exist(taken: bool) -> None:
    v = form()
    only_open(v)
    lost = lost_file()
    t = ask(lost, "station", "station")
    code = code_of(v) if taken else "0" * 15
    assert (state(t), form_of(lost)) == ("reviewer", None)
    assert form_of(v)
    p = Person()
    assert p.web.post("/reviews/next").json() == {"id": t}
    reply = p.decide(t, mark="written", as_written=code)
    if not taken:
        assert (reply.status_code, reply.json()["code"], state(t)) == (422, "unknown_station", "reviewer")
        return
    assert reply.json() == {"settled": True}
    check = p.web.post("/reviews/next").json()["id"]  # now the form that is there gets checked, and it stays counted
    assert one("SELECT version_id FROM tasks WHERE id = %s", check) == v and form_of(v)
    assert p.web.get(p.web.get(f"/reviews/{check}").json()["other_form_url"]).content.startswith(b"form lost")
    assert p.decide(check, not_usable=True).json() == {"settled": True}
    assert form_of(v) is None and form_of(lost)  # the waiting file took its place


def test_a_reviewer_moves_a_form_to_its_real_station() -> None:
    v, p = form(), Person()
    code = station_beside(v, 2)
    ask(v, "station", "station")
    assert code_of(v) != code and form_of(v)  # it stays counted until a reviewer decides
    assert review_station(p, v, code).json() == {"settled": True}
    assert form_of(v) and code_of(v) == code


def test_two_forms_on_each_others_stations_are_swapped() -> None:
    a, p, q = form(), Person(), Person()
    b = form_beside(a, 2)
    code_a, code_b = code_of(a), code_of(b)
    ask(a, "station", "station")
    sql("UPDATE tasks SET state = 'reviewer' WHERE version_id = %s", a)
    assert review_station(p, a, code_b).json() == {"settled": True}
    assert (form_of(a), bool(form_of(b))) == (None, True)
    assert review_station(q, b, code_a).json() == {"settled": True}
    assert form_of(a) and form_of(b) and (code_of(a), code_of(b)) == (code_b, code_a)


def test_a_file_sent_away_does_not_come_back() -> None:
    a, p = form(), Person()
    b = form_beside(a, 2)
    ask(a, "station", "station")
    sql("UPDATE tasks SET state = 'reviewer' WHERE version_id = %s", a)
    review_station(p, a, code_of(b))
    q = Person()
    assert review_station(q, b, code_of(b)).json() == {"settled": True}  # b was right all along
    assert form_of(b) and form_of(a) is None
    assert not sql("SELECT 1 FROM tasks WHERE version_id IN (%s, %s) AND state IN ('open', 'reviewer') AND field = 'station'", a, b)


def test_a_lost_file_with_several_possible_forms_needs_the_form_type() -> None:
    v = form()
    only_open(v)
    sql("""INSERT INTO seats (election_id, office, area_id, station_form_type) SELECT f.election_id, 'governor', a.id, '37A'
           FROM form_versions v JOIN forms f ON f.id = v.form_id JOIN areas a ON a.election_id = f.election_id AND a.kind = 'county'
           WHERE v.id = %s""", v)
    code, lost, p = station_beside(v, 2), lost_file(), Person()
    t = ask(lost, "station", "station")
    assert (state(t), form_of(lost)) == ("reviewer", None)
    assert p.web.post("/reviews/next").json() == {"id": t}
    assert p.decide(t, mark="written", as_written=code).json()["code"] == "form_type_needed"
    assert p.decide(t, mark="written", as_written=code, form_type="37A").json() == {"settled": True}
    assert one("SELECT f.form_type FROM forms f WHERE current_version_id = %s", lost) == "37A"
