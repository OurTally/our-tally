"""Ways a wrong form or a wrong number could be counted without the check that it needs."""
import types
from typing import Any

import numpy as np
import pytest
from settle_kit import (
    Place,
    agreed,
    n,
    one,
    people,
    place,
    report,
    reviewer,
    settle_ai,
    settle_ready,
    tally,
    tasks,
    v,
    version,
    votes,
    whole_form,
)
from worker_kit import FIELDS, new_version
from worker_kit import Place as OpenPlace

from app import handout, settle
from app.db import audit, tx
from app.workers import agreeing, prompts, which_station
from app.workers.form import load

__all__ = ["agreed", "place", "v"]


def mark(v: str, kind: str) -> None:
    """Someone reports the station or the whole form."""
    with tx() as c:
        assert settle.open_task(c, v, kind, kind, "report")


def free(v: str) -> bool:
    """Would a volunteer on a new phone be given a task of this form?"""
    who = {"helper": "h", "network": "n", "wide": "w", "agent": "a", "cookies": [], "trusted": True, "known_needed": 5, "again": False}
    with tx() as c:
        c.execute("UPDATE reports SET at = now() - interval '1 hour' WHERE version_id = %s", (v,))
        return c.execute(f"SELECT 1 {handout.FREE} AND t.version_id = %(v)s", who | {"v": v}).fetchone() is not None


@pytest.mark.parametrize("reported", [True, False])
def test_a_form_with_another_stations_code_waits_for_a_reviewer(place: Place, v: str, reported: bool) -> None:
    if reported:
        mark(v, "station")
    with tx() as c:
        c.execute("""UPDATE form_versions SET prep = '{"other_station": true}' WHERE id = %s""", (v,))
        settle_ai(c, v, 1, votes())
    assert (version(v)["votes_status"], tally(place), set(tasks(v, "reviewer"))) == ("needs_people", 0, {"station"})
    reviewer(v, "station", settle.Value(place.codes[0], None, "written"))
    assert (version(v)["votes_status"], tally(place)) == ("ai_agreed", 60)


@pytest.mark.parametrize("field", ["whole_form", "candidate_1"])
def test_volunteers_get_a_reported_form_only_after_the_ai_has_read_it(place: Place, v: str, field: str) -> None:
    if field == "whole_form":
        mark(v, field)
    else:
        report(v, field)
    assert not free(v)
    with tx() as c:
        settle_ai(c, v, 1, votes())
    assert free(v)


def test_staff_can_still_send_a_reported_form_to_volunteers_while_the_ai_is_down(place: Place, v: str) -> None:
    mark(v, "whole_form")
    with tx() as c:
        settle.advance(c, v, 1, "preprocessed")
        assert settle.send_to_people(c, place.election, "AI is down") == 1
        assert settle.send_to_people(c, place.election, "AI is down") == 0
    assert free(v)


@pytest.mark.parametrize("sent_for", ["this", "other", None])
def test_a_file_is_only_matched_in_the_election_it_was_sent_for(monkeypatch: pytest.MonkeyPatch, sent_for: str | None) -> None:
    here = OpenPlace(["Ann One", "Bob Two"])
    election = {"this": here.election, "other": "another-election", None: None}[sent_for]
    with tx() as c:
        v = new_version(c)
        audit(c, "service account", "file_received", {"version_id": v, "election_id": election})
    monkeypatch.setattr(which_station, "printed_codes", lambda *_: {"qr": here.code + "36", "code": ""})
    monkeypatch.setattr(which_station.ocr, "words", lambda _: [])
    monkeypatch.setattr(which_station.images, "straighten", lambda image: image)
    form = load(v, 1, ["received"])
    assert form
    assert which_station.match_station(form, np.zeros((10, 10, 3), np.uint8)) == (sent_for != "other")
    with tx() as c:
        assert (one(c, "SELECT form_id FROM form_versions WHERE id = %s", v)["form_id"] is None) == (sent_for == "other")


@pytest.mark.parametrize("swapped", [False, True])
def test_the_order_of_two_equal_readings_changes_nothing(swapped: bool) -> None:
    def seen(second: str) -> Any:
        written = dict(zip(FIELDS, ["100", second, "102", "200", "002", "000", "000", "102"], strict=True))
        return {f: prompts.value(x) for f, x in written.items()}
    form: Any = types.SimpleNamespace(fields=FIELDS, names={"candidate_1": "", "candidate_2": ""}, register=200,
                                      prep={"gate": True, "empty_boxes": [], "ink_at_border": []})
    readings = [agreeing.Reading("a", "prepared", seen("000")), agreeing.Reading("b", "prepared", seen("00"))]
    assert agreeing.weigh(form, readings[::-1] if swapped else readings)[1] == {"candidate_1", "candidate_2", "total", "valid", "rejected"}


def test_counted_numbers_over_a_new_register_are_held_although_the_proposed_ones_fit(place: Place, agreed: str) -> None:
    report(agreed, "candidate_1")
    people(agreed, "candidate_1", n(55))  # does not add up, so candidate 2 is asked about and 55 waits
    report(agreed, "rejected")
    people(agreed, "rejected", n(0))
    assert (version(agreed)["votes_status"], tally(place)) == ("under_review", 60)
    with tx() as c:
        c.execute("UPDATE stations SET registered_voters = 101 WHERE id = %s", (place.stations[0],))
        settle.register_changed(c, place.stations[0])
    assert (version(agreed)["votes_status"], tally(place)) == ("needs_people", 0)


def test_a_form_that_people_settled_counts_again_when_the_ai_reads_nothing(place: Place, agreed: str) -> None:
    mark(agreed, "whole_form")
    whole_form(agreed, votes())
    with tx() as c:
        settle.reprocess(c, agreed, "test")
        settle_ready(c, agreed, 2)
        settle.settle_ai(c, agreed, 2, {})
    assert (version(agreed)["votes_status"], tally(place)) == ("people_confirmed", 60)
