"""Made-up election data and drawn pictures for the pretend API. Every name and number here is invented."""
from functools import cache
from typing import Any

import cv2
import numpy as np

Row = dict[str, Any]

NAMES = ["Achieng Rosemary Naliaka", "Barasa Peter", "Chebet-Wanyonyi Emmanuel Christopher Kiprotich arap Lagat", "Dahir Halima Yusuf",
         "Ekai John", "Fondo Mwanaisha Kadzo", "Gathoni Esther", "Hamisi Juma"]
PARTIES = ["Example Party A", "Independent", "Example Party for the Long Name Movement of Kenya", "Example Party D", None, "Example Party F",
           "Independent", "Example Party H"]
FIELDS = [f"candidate_{i}" for i in range(1, 9)]
COUNTS = ["registered", "rejected", "objected", "disputed", "valid"]
LABELS = {"total": "Total in the candidate table", "registered": "Registered voters", "rejected": "Rejected votes",
          "objected": "Rejection objected to", "disputed": "Disputed votes", "valid": "Valid votes cast"}
AREAS: dict[int, Row] = {
    i: {"id": i, "kind": kind, "code": code, "name": name, "slug": name.lower().replace(" ", "-").replace("/", "-"), "parent_id": parent}
    for i, kind, code, name, parent in [
        (1, "country", "000", "Kenya", None), (2, "county", "901", "Mfano", 1), (3, "county", "902", "Mlima Mrefu", 1),
        (4, "constituency", "901", "Mfano North", 2), (5, "constituency", "902", "Mfano South and the Lake Islands", 2),
        (6, "ward", "9001", "Kijiji", 4), (7, "ward", "9002", "Bondeni/Soko Mjinga", 4)]}
SEATS: list[Row] = [
    {"id": 1, "office": "president", "area": AREAS[1]}, {"id": 2, "office": "mp", "area": AREAS[4]},
    {"id": 3, "office": "mp", "area": AREAS[5]}, {"id": 4, "office": "mca", "area": AREAS[6]}]
CANDIDATES: list[Row] = [{"candidate": f, "name": n, "party": p} for f, n, p in zip(FIELDS, NAMES, PARTIES, strict=True)]
CENTRES = ["Kijiji Primary School", "Example Secondary School", "St. Mary Magdalene and All Saints Catholic Church Nursery School Grounds",
           "Soko Social Hall"]
STATIONS: dict[str, Row] = {
    str(i): {"id": i, "code": f"9019019001{i % 4 + 1:03d}{(i + 3) // 4:02d}", "name": CENTRES[i % 4], "stream": (i + 3) // 4,
             "streams": 3, "election_id": "example-2027",
             "registered_voters": 700 - i, "ward": AREAS[6], "constituency": AREAS[4], "county": AREAS[2]} for i in range(1, 13)}
REMARKS = {f"frm_{n}": {"text": text, "mark": mark, "read_by": "ai", "at": "2027-08-10T19:50:00Z"} for n, mark, text in (
    (1, "written", "THE WERE [crossed out: TWO] THREE REJECTED BALLOT PAPERS. ONE VOTER CAME AFTER THE STATION WAS CLOSED AND WAS NOT ALLOWED TO VOTE."),
    (5, "blank", ""), (6, "unreadable", ""), (7, "written", "<b>NONE</b>"))}
MARKS: list[Row] = [
    {"problem": "wrong_number", "field": "candidate_2", "count": 3, "outcome": "checking", "reason": None, "decided_at": None},
    {"problem": "wrong_station", "field": "station", "count": 1, "outcome": "with_reviewer", "reason": None, "decided_at": None},
    {"problem": "wrong_number", "field": "candidate_1", "count": 2, "outcome": "corrected", "reason": "Volunteers gave the same answer",
     "decided_at": "2027-08-11T06:12:00Z"},
    {"problem": "wrong_number", "field": "valid", "count": 1, "outcome": "confirmed", "reason": "Volunteers gave the same answer",
     "decided_at": "2027-08-11T07:00:00Z"}]


def cell(value: int | None, mark: str = "written", by: str = "ai", written: str | None = None, review: bool = False) -> Row:
    text = written if written is not None else ("" if value is None else str(value))
    return {"value": value, "mark": mark, "as_written": text, "settled_by": by, "under_review": review, "people": 3 if by == "people" else None}


def make_form(i: int) -> Row:
    """Form 1 has a blank total, 2 has numbers being checked, 4 is under review, 5 has an unreadable box, 8 is not usable."""
    votes = [(i * 37 + k * 53) % 190 for k in range(8)]
    by = "people" if i % 3 == 0 else "ai"
    cells: Row = {f: cell(v, by=by, written=f"———{v:03d}") for f, v in zip(FIELDS, votes, strict=True)}
    cells |= {"total": cell(sum(votes), by=by), "registered": cell(700 - i, by=by), "rejected": cell(4, by=by),
              "objected": cell(0, by=by, written="000"), "disputed": cell(None, "dash_only", by), "valid": cell(sum(votes), by=by)}
    flags: list[str] = []
    status = "people_confirmed" if by == "people" else "ai_agreed"
    if i == 1:
        cells["total"], flags, status = cell(None, "blank", "people"), ["total_left_blank"], "people_confirmed"
    if i == 2:
        cells, status = {f: {"mark": "being_checked"} for f in cells}, "needs_people"  # no vote is sent while one is checked
    if i == 4:
        cells["candidate_2"], status, flags = cell(255, review=True), "under_review", ["sums_differ", "over_register"]
    if i == 5:
        cells["candidate_5"], flags = cell(None, "unreadable", "reviewer"), ["incomplete"]
    return {"cells": cells, "flags": flags, "votes_status": status}


FORMS = {f"frm_{i}": make_form(i) for i in range(1, 10)}


@cache
def picture(which: int) -> np.ndarray:
    """A drawn stand-in for a photo of a form. Nothing from a real form."""
    page = np.full((1754, 1240, 3), 238, np.uint8)

    def text(x: int, y: int, words: str, size: float = 0.8, thick: int = 2, font: int = cv2.FONT_HERSHEY_SIMPLEX) -> None:
        cv2.putText(page, words, (x, y), font, size, (45, 40, 40), thick, cv2.LINE_AA)

    text(70, 90, "EXAMPLE FORM - NOT REAL", 1.3, 3)
    text(70, 160, f"Polling station: {CENTRES[which % 4][:44]}")
    cells = FORMS[f"frm_{which}"]["cells"]
    for n, field in enumerate([*FIELDS, "total", *COUNTS]):
        y = 260 + n * 88
        cv2.rectangle(page, (60, y), (1180, y + 88), (120, 120, 120), 2)
        cv2.line(page, (760, y), (760, y + 88), (120, 120, 120), 2)
        text(80, y + 54, f"{n + 1}. {NAMES[n][:34]}" if n < 8 else LABELS[field])
        shown = 147 if cells[field]["mark"] == "being_checked" else cells[field]["value"]
        if shown is not None:
            text(980, y + 66, f"{shown:03d}", 1.9, 3, cv2.FONT_HERSHEY_SCRIPT_SIMPLEX)
    tilt = cv2.getRotationMatrix2D((620, 877), -0.6, 1)
    return np.asarray(cv2.warpAffine(page, tilt, (1240, 1754), borderValue=(90, 110, 130)))


def row_picture(row: int) -> np.ndarray:
    """Long and low, like the real rows: the rows above and below are paler."""
    page = np.full((60, 1400, 3), 238, np.uint8)
    for n, y in ((row - 1, 2), (row, 40), (row + 1, 78)):
        ink = (45, 40, 40) if n == row else (175, 170, 170)
        cv2.line(page, (30, y + 10), (1375, y + 10), (120, 120, 120), 1)
        cv2.putText(page, f"{n + 1}. {NAMES[n % 8][:34]}", (60, y), cv2.FONT_HERSHEY_SIMPLEX, 0.5, ink, 1, cv2.LINE_AA)
        cv2.putText(page, f"{n * 53 % 400:03d}", (1265, y), cv2.FONT_HERSHEY_SCRIPT_SIMPLEX, 0.9, ink, 2, cv2.LINE_AA)
    return page
