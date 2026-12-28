"""Published sets of results, against the real database and storage."""
# ruff: noqa: F401, F811 - fixtures are imported by name
import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from seat_kit import open_seats
from snapshot_kit import SECRET, Election, edit, election, load, published, rows, sql, verify

from app import snapshots, storage
from app.config import settings
from app.db import audit, tx
from app.snapshots import publish

SHOWN = re.compile(rf"(?<![0-9a-f]){SECRET}(?![0-9a-f])")  # not by chance inside one of the hashes


def test_a_half_written_set_is_never_shown(election: Election, published: Path, tmp_path: Path,
                                           monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    pointer = f"results/{election.id}/latest.json"
    before, real, written = storage.get(pointer), storage.put, []

    def breaks(key: str, data: bytes, kind: str) -> None:
        if key.endswith("manifest.json"):
            raise ConnectionError("storage went away")
        written.append(key)
        real(key, data, kind)

    election.settle(2)
    monkeypatch.setattr(storage, "put", breaks)
    with pytest.raises(ConnectionError):
        publish(election.id)
    monkeypatch.undo()
    assert written and storage.get(pointer) == before
    copy = election.copy(tmp_path / "after")
    assert verify(copy)[0] == 0
    code, text = verify(copy / written[0].split("/")[2])
    assert code == 2 and "no finished set" in text
    assert publish(election.id)  # the next run succeeds
    assert load(election.copy(tmp_path / "again") / "latest.json")["snapshot"] != published.name


def test_nothing_new_is_written_when_nothing_changed(election: Election, published: Path) -> None:
    def keys() -> int:
        return storage.client().list_objects_v2(Bucket=settings.s3_bucket, Prefix=f"results/{election.id}/")["KeyCount"]

    before = keys()
    assert publish(election.id) is None and keys() == before


def test_runs_at_the_same_moment_write_one_set(election: Election) -> None:
    election.settle(0)
    with ThreadPoolExecutor(4) as pool:
        assert sum(name is not None for name in pool.map(publish, [election.id] * 4)) == 1


def test_the_log_continues_from_the_set_before(election: Election, published: Path, tmp_path: Path) -> None:
    election.settle(2)
    folder = election.publish(tmp_path / "next")
    first, second = load(published / "manifest.json"), load(folder / "manifest.json")
    assert second["previous"] == first["snapshot"] == published.name
    assert (second["audit"]["after_seq"], second["audit"]["after_hash"]) == (first["audit"]["seq"], first["audit"]["hash"])
    assert verify(folder)[0] == 0


def test_a_rewritten_database_log_stops_publishing(election: Election, published: Path,
                                                   monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    election.settle(2)
    manifest = load(published / "manifest.json")
    manifest["audit"]["hash"] = "f" * 64
    monkeypatch.setattr(snapshots, "_latest", lambda _: manifest)
    with pytest.raises(RuntimeError, match="no longer holds"):
        publish(election.id)


def test_blank_is_never_zero(election: Election, tmp_path: Path) -> None:
    election.settle(0, candidate_1=None)
    election.settle(2, candidate_1=None)
    folder = election.publish(tmp_path / "copy")
    nobody = load(folder / "totals.json")["seats"][0]["candidates"][0]
    assert nobody["ai_agreed"] is None and nobody["stations_without_a_number"] == 2
    assert verify(folder)[0] == 0
    edit(folder, "totals.json", lambda x: x["seats"][0]["candidates"][0].update(ai_agreed=0), cover_up=True)
    assert "published 0, but the station rows give no number" in verify(folder)[1]
    edit(folder, "stations/mca.jsonl", lambda x: x[0]["fields"]["candidate_1"].update(value=0), cover_up=True)
    assert "Blank is never zero" in verify(folder)[1]


def test_a_written_zero_stays_zero(election: Election, tmp_path: Path) -> None:
    election.settle(0, candidate_1=0)
    folder = election.publish(tmp_path / "copy")
    assert load(folder / "totals.json")["seats"][0]["candidates"][0]["ai_agreed"] == 0
    assert verify(folder)[0] == 0


def test_a_hidden_number_is_in_no_file(election: Election, published: Path) -> None:
    files = [p for p in published.rglob("*") if p.is_file()]
    assert len(files) == 8 and not [p.name for p in files if SHOWN.search(p.read_text())]
    assert rows(published)[1]["fields"]["candidate_2"] == {"mark": "being_checked"}
    hidden = rows(published)[1]["version_id"]
    log = next(r for r in load(published / "audit.jsonl") if (d := r.get("detail")) and d.get("version_id") == hidden and "values" in d)
    assert log["detail_text"] is None and log["detail"]["values"]["candidate_2"] == {"mark": "being_checked"}
    assert "hold a number still being checked" in verify(published)[1]
    edit(published, "stations/mca.jsonl", lambda x: x[1]["fields"]["candidate_2"].update(value=SECRET), cover_up=True)
    assert "still being checked, but more than that was published" in verify(published)[1]


def test_a_proposed_number_is_in_no_file_and_the_old_set_stays_counted(election: Election, tmp_path: Path) -> None:
    version = election.settle(0, "under_review")
    answer = {"candidate_1": {"as_written": str(SECRET), "value": SECRET, "mark": "written"}}
    task = election.decide(version, "candidate_1", answer, "people")
    sql("""INSERT INTO proposed_results (version_id, field, as_written, value, mark, settled_by, answers_needed, task_id,
        reason) VALUES (%s, 'candidate_1', %s, %s, 'written', 'people', 3, %s, 'r')""", version, str(SECRET), SECRET, task)  # fmt: skip
    sql("UPDATE field_results SET under_review = true WHERE version_id = %s AND field = 'candidate_1'", version)
    folder = election.publish(tmp_path / "copy")
    assert not [p.name for p in folder.rglob("*") if p.is_file() and SHOWN.search(p.read_text())]
    shown = rows(folder)[0]["fields"]["candidate_1"]
    assert (shown["value"], shown["under_review"]) == (60, True)
    seat = load(folder / "totals.json")["seats"][0]
    assert [k["ai_agreed"] for k in seat["candidates"]] == [60, 40]
    assert (seat["tallied"], seat["under_review"]) == (1, 1)
    assert verify(folder)[0] == 0


def test_a_replaced_form_is_counted_once_with_its_new_numbers(election: Election, published: Path, tmp_path: Path) -> None:
    new = election.arrive(0)
    waiting = election.publish(tmp_path / "waiting")
    assert load(waiting / "totals.json")["seats"][0]["candidates"][0]["ai_agreed"] is None
    assert rows(waiting)[0]["version_id"] == new and not rows(waiting)[0]["tallied"]
    election.settle(0, candidate_1=50, total=90, valid=90)
    done = election.publish(tmp_path / "done")
    assert load(done / "totals.json")["seats"][0]["candidates"][0]["ai_agreed"] == 50
    assert len(rows(done)) == 3
    assert verify(waiting)[0] == verify(done)[0] == verify(published)[0] == 0


def test_over_the_register_is_held_until_a_reviewer_decides(election: Election, tmp_path: Path) -> None:
    version = election.settle(0, candidate_1=300, total=340, valid=340)
    sql("UPDATE form_versions SET flags = '{over_register}' WHERE id = %s", version)
    held = election.publish(tmp_path / "held")
    assert load(held / "totals.json")["seats"][0]["held"] == 1
    assert load(held / "flags.json")[0]["flags"] == ["over_register"]
    assert verify(held)[0] == 0
    edit(held, "stations/mca.jsonl", lambda x: x[0].update(flags=[], tallied=True), cover_up=True)
    assert "tallied with more votes than registered voters" in verify(held)[1]

    answer = {r.pop("field"): r for r in sql("SELECT field, as_written, value, mark::text FROM field_results WHERE version_id = %s", version)}
    task = election.decide(version, "whole_form", answer, "reviewer")
    sql("UPDATE field_results SET settled_by = 'reviewer', reading_ids = NULL, task_id = %s WHERE version_id = %s", task, version)
    sql("""UPDATE form_versions SET votes_status = 'people_confirmed', over_approved = %s WHERE id = %s""",
        json.dumps({"candidate_1": 300, "candidate_2": SECRET}), version)
    decided = election.publish(tmp_path / "decided")
    first = load(decided / "totals.json")["seats"][0]["candidates"][0]
    assert (first["ai_agreed"], first["people_confirmed"]) == (None, 300)
    assert str(SECRET) not in (decided / "stations/mca.jsonl").read_text()  # the approved figures are never copied
    assert verify(decided)[0] == 0


def test_seats_of_different_sizes_each_get_their_own_stations(election: Election, tmp_path: Path) -> None:
    parent = sql("SELECT id FROM areas WHERE election_id = %s AND kind = 'country'", election.id)[0]["id"]
    sql("INSERT INTO seats (election_id, office, area_id, station_form_type) VALUES (%s, 'president', %s, '34A')",
        election.id, parent)  # fmt: skip
    with tx() as c:
        c.execute("INSERT INTO candidates (seat_id, ballot_order, name) SELECT max(id), 1, 'x' FROM seats WHERE election_id = %s", (election.id,))
        open_seats(c, election.id)
    for kind, code in (("county", "005"), ("constituency", "025"), ("ward", "0121")):
        parent = sql("""INSERT INTO areas (election_id, kind, code, name, parent_id) VALUES (%s, %s, %s, 'Lamu', %s)
                        RETURNING id""", election.id, kind, code, parent)[0]["id"]
    sql("""INSERT INTO stations (election_id, ward_id, code, centre_code, centre_name, stream, registered_voters)
           VALUES (%s, %s, '005025012100101', '001', 'School', 1, 150)""", election.id, parent)
    election.settle(0)
    folder = election.publish(tmp_path / "copy")
    assert len(load(folder / "stations/president.jsonl")) == 4 and len(rows(folder)) == 3
    result, text = verify(folder)
    assert result == 0, text


def test_a_draft_election_is_not_published(election: Election) -> None:
    sql("UPDATE elections SET status = 'draft' WHERE id = %s", election.id)
    with pytest.raises(LookupError):
        publish(election.id)
