"""The separate program in verify/ finds what was changed in a published set."""
# ruff: noqa: F401, F811 - fixtures are imported by name
import functools
import http.server
import json
import shutil
import threading
from pathlib import Path

import pytest
from snapshot_kit import Election, edit, election, load, published, rows, verify

from app.db import Row, audit


def test_a_good_set_passes_from_a_folder_and_over_the_web(election: Election, published: Path, tmp_path: Path) -> None:
    seat = load(published / "totals.json")["seats"][0]
    assert [(k["ai_agreed"], k["people_confirmed"]) for k in seat["candidates"]] == [(60, None), (40, None)]
    figures = ("forms_total", "tallied", "confirmed", "waiting", "missing", "held", "under_review")
    assert [seat[k] for k in figures] == [3, 1, 0, 1, 1, 0, 0]
    code, text = verify(published)
    assert code == 0 and "everything checked is consistent" in text, text

    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(published.parent))
    handler.log_message = lambda *_: None  # type: ignore[attr-defined]
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        code, text = verify(f"http://127.0.0.1:{server.server_port}", "--save", tmp_path / "saved")
        server.shutdown()
    assert code == 0, text
    assert verify(tmp_path / "saved", "--compare", published)[0] == 0


@pytest.mark.parametrize("cover_up", [False, True])
def test_a_changed_total_is_found(published: Path, cover_up: bool) -> None:
    edit(published, "totals.json", lambda x: x["seats"][0]["candidates"][0].update(ai_agreed=61), cover_up)
    code, text = verify(published)
    assert code == 1 and "published 61, but the station rows give 60" in text
    assert ("totals.json was changed" in text) is not cover_up


@pytest.mark.parametrize("cover_up", [False, True])
def test_a_changed_station_row_is_found(published: Path, cover_up: bool) -> None:
    edit(published, "stations/mca.jsonl", lambda x: x[0]["fields"]["candidate_2"].update(value=41), cover_up)
    code, text = verify(published)
    assert code == 1 and "published 40, but the station rows give 41" in text
    assert ("stations/mca.jsonl was changed" in text) is not cover_up


def test_a_station_left_out_or_wrongly_counted_is_found(published: Path, tmp_path: Path) -> None:
    other = shutil.copytree(published, tmp_path / "other")
    edit(published, "stations/mca.jsonl", lambda x: x.pop(2), cover_up=True)
    assert "1 station(s) in the register have no row" in verify(published)[1]
    edit(other, "stations/mca.jsonl", lambda x: x[1].update(tallied=True), cover_up=True)
    assert "tallied, but should not be" in verify(other)[1]


def test_a_form_that_only_ai_read_cannot_be_called_confirmed(published: Path) -> None:
    edit(published, "stations/mca.jsonl", lambda x: x[0].update(confirmed=True), cover_up=True)
    assert "marked as confirmed, but who settled its numbers says otherwise" in verify(published)[1]


def test_a_missing_file_is_found(published: Path) -> None:
    (published / "register.jsonl").unlink()
    code, text = verify(published)
    assert code == 1 and "register.jsonl is missing" in text


def test_a_changed_log_is_found(published: Path) -> None:
    def rewrite(log: list[Row]) -> None:
        row = next(r for r in log if "60" in (r["detail_text"] or ""))
        row["detail_text"] = row["detail_text"].replace("60", "61")

    edit(published, "audit.jsonl", rewrite, cover_up=True)
    assert "was changed after it was written" in verify(published)[1]
    edit(published, "audit.jsonl", lambda log: log.pop(0), cover_up=True)
    assert "The change log is broken" in verify(published)[1]


def test_two_copies_that_differ(published: Path, tmp_path: Path) -> None:
    other = shutil.copytree(published, tmp_path / "other")
    edit(other, "stations/mca.jsonl", lambda x: x[2].update(source_url="elsewhere"), cover_up=True)
    code, text = verify(published, "--compare", other)
    assert code == 1 and "stations/mca.jsonl is not the same" in text and "Stations that differ: 004019009400301" in text
