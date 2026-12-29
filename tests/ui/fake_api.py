"""A pretend API with made-up data, so the pages can be tried without a database.
Run: uv run uvicorn tests.ui.fake_api:app --port 58110      Then see tests/ui/drive.py"""
import hashlib

from fastapi import FastAPI, Request, Response

from app.config import settings
from app.routes.web import router, show
from app.small import SmallRoute
from app.workers import images
from tests.ui import fake_data, fake_helping
from tests.ui.fake_data import (
    AREAS,
    CANDIDATES,
    CENTRES,
    COUNTS,
    FIELDS,
    FORMS,
    MARKS,
    SEATS,
    STATIONS,
    Row,
    cell,
    picture,
)
from tests.ui.fake_state import Json, jpeg, photo, problem, state

app = FastAPI()
app.router.route_class = SmallRoute
app.include_router(fake_helping.router)


# Pages the real server fills with numbers. Here they stay empty, so that the scripts have to draw all of it.
@app.get("/")
@app.get("/{year:int}/{rest:path}")
@app.get("/by-election-2026-11/{rest:path}")
def results_page(request: Request, rest: str = "") -> Response:
    return show(request, "home")


@app.get("/find")
def find_page(request: Request) -> Response:
    return show(request, "find")


@app.get("/compare/{form_id}")
def compare_page(request: Request, form_id: str) -> Response:
    return show(request, "compare")


@app.get("/form/{form_id}")
def form_page(request: Request, form_id: str) -> Response:
    return show(request, "form", fills={'<div id="form">': f'<div id="form" data-id="{form_id}">'})


@app.get("/station/{station}")
def station_page(request: Request, station: str) -> Response:
    return show(request, "station", fills={'<div id="station">': f'<div id="station" data-id="{station}" data-office="">'})


def address_of(station: str) -> str:
    return f"/form/frm_{station}" if f"frm_{station}" in FORMS else f"/station/{station}"


# Public ------------------------------------------------------------------------------------------------------
@app.get("/elections")
def elections() -> Row:
    return {"next_cursor": None, "items": [{"id": "draft-28", "name": "Draft", "held_on": "2028-08-10", "status": "draft", "slug": None},
                      {"id": "example-2027", "name": "Example general election 2027", "held_on": "2027-08-10", "status": "open", "slug": "2027"},
                          {"id": "example-by", "name": "Kijiji by-election", "held_on": "2026-11-26", "status": "closed", "slug": "by-election-2026-11"}]}


@app.get("/elections/{election}/seats")
def seats(election: str, office: str = "", area: int = 0) -> Row:
    here = SEATS if election == "example-2027" else SEATS[3:]
    return {"offices": sorted({s["office"] for s in here}), "items": [s for s in here if office in ("", s["office"]) and area in (0, s["area"]["id"])], "next_cursor": None}


@app.get("/elections/{election}/seats/{seat}")
def one_seat(election: str, seat: int) -> Row:
    return {**next(s for s in SEATS if s["id"] == seat), "candidates": CANDIDATES}


@app.get("/elections/{election}/areas")
def areas(election: str, parent: int = 1) -> Row:
    return {"items": [{**a, "stations": 12, **FAR} for a in AREAS.values() if a["parent_id"] == parent]}


FAR = {"forms_total": 12, "tallied": 8, "confirmed": 3, "waiting": 2, "missing": 2}


def turnout(forms: int, voted: int | None, registered: int | None) -> Row:
    return {"turnout_forms": forms, "voted": voted, "turnout_registered_voters": registered, "over_register": 0,
            "registered_voters": 8322, "turnout": round(voted / registered, 4) if voted and registered else None}


@app.get("/results")
def results(election: str, seat: str, area: str = "") -> Row:
    totals = {f: {"ai": 0, "people": 0, "reviewer": 0} for f in FIELDS}
    tallied = seat in ("1", "4")
    for form in FORMS.values() if tallied else ():
        for f in FIELDS:
            if form["cells"][f].get("value") is not None:
                totals[f][form["cells"][f]["settled_by"]] += form["cells"][f]["value"] * 971
    return {"candidates": [{**c, "ai_agreed": totals[c["candidate"]]["ai"] or None,
                            "people_confirmed": totals[c["candidate"]]["people"] or None,
                            "stations_without_a_number": int(tallied and c["candidate"] == "candidate_5")}
                           for c in CANDIDATES],
            **(turnout(8, 3105, 5564) if tallied else turnout(0, None, None)),
            "updated_at": "2027-08-11T06:12:00Z" if tallied else None,
            **(FAR if tallied else {"forms_total": 12, "tallied": 0, "confirmed": 0, "waiting": 0, "missing": 12}), "held": 0, "under_review": 1}


@app.get("/results/spread")
def spread(election: str, seat: str, area: int = 0) -> Row:
    """Adds up to `results`. In a ward every polling station; elsewhere the areas inside, which share the votes 2 to 1."""
    if AREAS.get(area, {}).get("kind") != "ward":
        whole = {c["candidate"]: (c["ai_agreed"] or 0) + (c["people_confirmed"] or 0) for c in results(election, seat)["candidates"]}
        inside = [a for a in AREAS.values() if a["parent_id"] == (area or next(s["area"]["id"] for s in SEATS if str(s["id"]) == seat))]
        rest = [{f: n - 2 * n // 3 if len(inside) > 1 else n for f, n in whole.items()}, {f: 2 * n // 3 for f, n in whole.items()}]
        return {"result": results(election, seat), "inside": "areas", "items": [{**a, **{k: n // len(inside) for k, n in FAR.items()}, "votes": v} for a, v in zip(inside, rest, strict=False)]}
    items = []
    for i, s in sorted(STATIONS.items(), key=lambda x: (x[1]["name"], x[1]["stream"])):
        form, tallied = FORMS.get(f"frm_{i}"), i != "2" and f"frm_{i}" in FORMS
        votes = {f: None if form["cells"][f].get("value") is None else form["cells"][f]["value"] * 971 for f in FIELDS} if form and tallied else None
        items.append({"id": s["id"], "name": s["name"], "stream": s["stream"], "place": CENTRES.index(s["name"]), "address": address_of(i), "form_id": f"frm_{i}" if form else None,
                      "forms_total": 1, "tallied": int(tallied), "missing": int(not form), "waiting": int(i == "2"), "votes": votes})
    return {"result": results(election, seat), "inside": "stations", "items": items}


@app.get("/results/stream")
def stream() -> Response:
    return Response(status_code=204)  # a browser then stops asking, and the page asks for the results every minute or two


@app.get("/places")
def places(election: str, q: str = "", area: str = "", cursor: int = 0, limit: int = 8) -> Row:
    def far(some: list[Row]) -> Row:
        kinds = [s["id"] % 4 for s in some]
        return {"forms_total": len(some), "tallied": kinds.count(0) + kinds.count(1), "confirmed": kinds.count(0), "waiting": kinds.count(2), "missing": kinds.count(3)}

    found: list[Row] = []
    for name in sorted({s["name"] for s in STATIONS.values()}):
        here = sorted((s for s in STATIONS.values() if s["name"] == name), key=lambda s: s["stream"])
        if q.lower() in name.lower() and area in ("", "6"):
            found.append({"name": name, "ward": "Kijiji", "constituency": "Mfano North", "county": "Mfano",
                          "registered_voters": sum(s["registered_voters"] for s in here), **far(here), "stations": [
                {"id": s["id"], "stream": s["stream"], **far([s]), "address": address_of(str(s["id"])),
                 "form_id": f"frm_{s['id']}" if f"frm_{s['id']}" in FORMS else None} for s in here]})
    found += [{**p, "name": f"Example School {n}", "stations": p["stations"][:1]} for n, p in enumerate(found[:1] * 9)] if area else []
    return {"items": found[cursor:cursor + limit], "next_cursor": str(cursor + limit) if len(found) > cursor + limit else None}


@app.get("/stations/{station}")
def one_station(station: str) -> Row:
    if station not in STATIONS:
        raise problem(404, "not_found", "No such station.")
    form = FORMS.get(f"frm_{station}")
    return {**STATIONS[station], "forms": [
        {"id": f"frm_{station}" if form else None, "form_type": "34A", "seat": "president", "address": address_of(station),
         "votes_status": "not_usable" if station == "8" else form["votes_status"] if form else None}]}


@app.get("/forms/{form_id}")
def one_form(form_id: str) -> Row:
    derived = form_id == "frm_b"
    if not derived and form_id not in FORMS:
        raise problem(404, "not_found", "No such form.")
    which = "3" if derived else form_id[4:]
    form = FORMS[f"frm_{which}"]
    cells = form["cells"]
    return {"id": form_id, "station": None if derived else STATIONS[which], "area": AREAS[6] if derived else None, "version": f"ver_{which}",
            "seat": "mca" if derived else "president", "form_type": "36B" if derived else "34A", "tallied": form_id not in ("frm_2", "frm_8"),
            "votes_status": "not_usable" if form_id == "frm_8" else form["votes_status"], "details_status": "waiting", "flags": form["flags"],
            "votes": [{**c, **cells[c["candidate"]]} for c in CANDIDATES], "total_valid_votes": cells["total"],
            "counts": {f: cells[f] for f in COUNTS}, "voted": 412, "turnout": 0.5935, "marks": MARKS if form_id == "frm_4" else [], "compared": derived, "remarks": fake_data.REMARKS.get(form_id),
            "not_usable_reason": "The photo shows a form for a different ward." if form_id == "frm_8" else None,
            "image": {"url": f"/fake-photo/{which}", "sha256": hashlib.sha256(which.encode()).hexdigest(), "media_type": "image/jpeg"},
            "source_url": "https://forms.iebc.or.ke/result_forms/live/example/F34A.PDF", "fetched_at": "2027-08-10T19:42:07Z"}


@app.get("/forms/{form_id}/history")
def history(form_id: str) -> Row:
    return {"items": [
        {"at": "2027-08-10T19:42:07Z", "kind": "file", "text": "We received this form.", "image_url": "/fake-photo/1", "sha256": "ab" * 32},
        {"at": "2027-08-10T19:44:51Z", "kind": "settled", "field": "candidate_1", "text": "AI readings agreed.",
         "values": {"candidate_1": cell(5749)}},
        {"at": "2027-08-10T19:44:51Z", "kind": "settled", "field": "candidate_2", "text": "AI readings agreed.", "values": {"candidate_2": cell(12)}},
        {"at": "2027-08-11T06:12:00Z", "kind": "correction", "field": "candidate_1", "text": "Corrected. Decided by people.", "old": cell(5749), "new": cell(549),
         "reason": "Volunteers gave the same answer"}]}


@app.get("/forms/{form_id}/comparison")
def comparison(form_id: str) -> Row:
    kinds = {"1": "differs", "2": "not_settled_yet", "4": "differs", "7": "station_not_listed", "11": "differs", "10": "station_form_missing"}
    rows = []
    for i, s in STATIONS.items():
        ours = {f: cell((int(i) * 37 + k * 53) % 190) for k, f in enumerate(FIELDS)}
        differing = {"1": ["candidate_2"], "4": ["candidate_2", "candidate_3"]}.get(i, [])
        theirs = ours | {f: cell(225) if f == "candidate_2" else cell(None, "blank") for f in differing}
        rows.append({"row_code": s["code"], "station": None if i == "7" else s, "result": kinds.get(i, "matches"), "differing": ["row_missing"] if i == "11" else differing, "ours": ours,
                     "cells": theirs, "station_form_id": f"frm_{i}" if f"frm_{i}" in FORMS else None})
    return {"form_id": form_id, "rows": rows, "next_cursor": None}


@app.get("/files/derived/{sha}/{name}.jpg")
def our_copy(sha: str, name: str) -> Response:
    which = next(int(i[4:]) for i in FORMS if hashlib.sha256(i[4:].encode()).hexdigest() == sha)
    return jpeg(images.shrink(picture(which), 1000) if name == "small" else picture(which))


@app.get("/fake-photo/{which}")
def shown_photo(which: int) -> Response:
    return photo(which)


@app.post("/reports", status_code=202)
def report(body: Json) -> Row:
    number = body.get("problem") == "wrong_number"
    if not number and body.get("problem") not in ("wrong_station", "wrong_form", "bad_photo", "other") or number != ("field" in body):
        raise problem(422, "wrong_fields", "Wrong fields.")
    state["reports"].append(body)
    return {"received": True}


@app.get("/config")
def config() -> Row:
    return {"poll_seconds": 120, "turnstile_site_key": settings.turnstile_site_key or None}


# For the test driver: change how the pretend API behaves, and see what it was sent -------------------------------

@app.post("/_fake/{mode}")
def set_mode(mode: str) -> Row:
    state["mode"] = mode
    state["active"] = None
    settings.turnstile_site_key = "made-up-key" if mode == "bot_check" else ""
    if mode == "struck":
        state.update({"name": None, "struck": {"name_removed": True, "progress_reset": True}})
    if mode == "forget_messages":
        state["messages"] = None
    return {}


@app.get("/_fake")
def look() -> Row:
    return state


app.include_router(router)  # last: it has a page for every other address
