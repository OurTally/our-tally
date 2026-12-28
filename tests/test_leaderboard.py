"""The volunteer leaderboard: who is on it, and which names are allowed."""
import json

import pytest
from board_kit import board, code, empty_board, hour_passes, join, name_id
from crowd_kit import Phone, ask, clean, form, known_items, one, sql

from app import leaderboard

__all__ = ["clean", "empty_board"]


def test_nobody_appears_without_a_name_and_the_reply_links_a_name_to_nothing() -> None:
    known_items(1)
    a, b = Phone(trusted=False), Phone()
    a.do("8")  # a wrong answer to a known item counts like any other
    ask(form())
    claim = b.next()
    b.answer(claim)
    assert join(a, "  Night   Owl ") == 204
    hour_passes()
    seen = board(a)
    assert set(seen) == {"numbers_read", "counted_to", "top", "you", "can_choose_name"}
    mine = {"id": name_id("Night Owl"), "place": 1, "name": "Night Owl", "level": 1, "count": 1}
    assert seen["top"] == [mine] and seen["you"] == mine
    assert board(b)["you"] is None and board(b)["top"] == [mine]
    private = sql("SELECT h.id, h.cookie_sha, h.network_sha, s.id, k.id, k.task_id, t.version_id FROM helpers h JOIN claims k ON k.helper_id = h.id"
                  " JOIN tasks t ON t.id = k.task_id JOIN helper_sessions s ON s.helper_id = h.id WHERE h.id = ANY(%s)", [a.id, b.id])
    assert private and not any(str(v) in json.dumps(seen) for r in private for v in r.values())
    assert not sql("SELECT 1 FROM audit_log WHERE detail::text ILIKE '%%night%%'")
    assert a.web.delete("/helpers/me/name").status_code == 204
    assert (board(a)["top"], board(a)["you"]) == ([], None)


def test_numbers_move_only_with_the_hourly_count() -> None:
    p = Phone()
    assert join(p, "Kahawa") == 204
    hour_passes()
    board(p)
    ask(form())
    p.do()
    assert board(p)["you"]["count"] == 0
    assert join(p, "Kahawa Two") == 204  # choosing a name again does not count again
    assert board(p)["you"]["count"] == 0
    hour_passes()
    assert board(p)["you"]["count"] == 1


@pytest.mark.parametrize("change", ["suspended = true", "trusted = false"])
def test_people_drop_off_only_with_a_new_day_and_are_not_told(change: str) -> None:
    p = Phone()
    join(p, "Kiboko")
    hour_passes(day=True)
    assert board(p)["top"]
    sql(f"UPDATE helpers SET {change} WHERE id = %s", p.id)
    hour_passes()
    assert board(p)["top"]
    hour_passes(day=True)
    seen = board(p)
    assert seen["top"] == [] and seen["you"]["name"] == "Kiboko" and seen["can_choose_name"]


def test_levels_are_the_ones_on_the_phone() -> None:
    assert [leaderboard.level_of(n) for n in (0, 1, 3, 4, 78, 79, 1690, 1691, 9999)] == [0, 1, 1, 2, 9, 10, 49, 50, 50]


# Names --------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", [
    "A", "a" * 21, "Ann!", "Ann\u200dB", "\u0410nna", "Tea\u3164Time", "g\u0251to", "call 0712345678", "071 23 45 678", "\u202eAnn", "<b>x</b>"])
def test_names_that_are_not_valid(name: str) -> None:
    assert code(Phone(), name) == (422, "name_not_valid")


def test_names_of_candidates_parties_and_offices_are_refused_and_ordinary_names_are_not() -> None:
    v = form()
    seat = one("SELECT f.seat_id FROM form_versions v JOIN forms f ON f.id = v.form_id WHERE v.id = %s", v)
    ward = one("""INSERT INTO seats (election_id, office, area_id, station_form_type) SELECT election_id, 'mca', id, '39A' FROM areas
                  WHERE kind = 'ward' AND election_id = (SELECT election_id FROM seats WHERE id = %s) RETURNING id""", seat)
    sql("ALTER TABLE candidates DISABLE TRIGGER candidates_fixed")
    sql("INSERT INTO candidates (seat_id, ballot_order, name, party) VALUES (%s, 7, 'Zuberi Tembo Kifaru', 'Example Unity Party'), "
        "(%s, 1, 'Mary Wanjiku Moraa', 'EUP')", seat, ward)
    sql("ALTER TABLE candidates ENABLE TRIGGER candidates_fixed")
    p = Phone()
    for name in ("Vote Kifaru", "TEMB0 2027", "Team Kífaru", "mary moraa", "Moraa Wanjiku", "Example Unity Party", "EUP boy",
                 "I E B C", "1EBC", "Our Tally", "OurTa11y team"):
        assert code(p, name) == (422, "name_not_allowed"), name
    for name in ("Zuberi", "Mary", "Moraa", "Mama Mboga 7", "Neupane", "N\u0129na"):
        assert join(p, name) == 204, name


def test_two_people_cannot_have_names_that_look_the_same() -> None:
    a, b = Phone(), Phone()
    assert join(a, "Tea Lover") == 204
    for name in ("TEA LOVER", "Tea L0ver", "T\u00e9alover"):
        assert code(b, name) == (409, "name_taken"), name
    assert join(a, "tea lover") == 204


def test_forgetting_the_phone_removes_the_name() -> None:
    p = Phone()
    join(p, "Mvua")
    assert p.web.delete("/helpers/me").status_code == 204
    assert not sql("SELECT 1 FROM leaderboard_names WHERE helper_id = %s", p.id)
