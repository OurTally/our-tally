"""The pretend API for people who help: numbers to read, answers, messages and the leaderboard."""
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Cookie, Response

from app.config import settings
from tests.ui import fake_leaders
from tests.ui.fake_data import FIELDS, LABELS, Row, row_picture
from tests.ui.fake_state import Json, busy, jpeg, photo, problem, state

router = APIRouter()
router.include_router(fake_leaders.router)
LEADERS = [("Night Owl", 412), ("Mama Mboga 7", 388), ("Kahawa", 301), ("Simba wa Meru", 264), ("Tea Time", 250), ("Sharp Pencil", 198),
           ("Matatu 111", 176), ("Ugali Power", 154), ("Cool Breeze", 133), ("Twenty letters names", 1)]


def level(n: int) -> int:
    return max(x for x in range(51) if round(x ** 1.9) <= n)


@router.get("/leaders")
def leaders() -> Row:
    top = [{"id": f"nam_{i}", "place": i, "name": name, "level": level(n), "count": n} for i, (name, n) in enumerate(LEADERS, 1)]
    struck, state["struck"] = state["struck"], None
    return {"numbers_read": {"this_week": 1204, "all_time": 9120}, "counted_to": "2027-08-11T06:00:00Z", "top": top, "can_choose_name": True,
            "you": {"id": "nam_you", "place": 86, "name": state["name"], "level": level(33), "count": 33} if state["name"] else None,
            **({"notice": struck} if struck else {})}


@router.put("/helpers/me/name", status_code=204)
def join_leaders(body: Json, helper: str | None = Cookie(None)) -> None:
    if not helper:
        raise problem(401, "not_started", "Start helping first.")
    if body["name"] in dict(LEADERS):
        raise problem(409, "name_taken", "From the server.")
    state["name"] = body["name"]


@router.delete("/helpers/me/name", status_code=204)
def leave_leaders() -> None:
    state["name"] = None


@router.post("/leaders/{name}/report")
def report_name(name: str) -> Row:
    state["reports"].append(name)
    return {"received": True}


@router.post("/shared", status_code=204)
def shared(body: Json) -> None:
    state["shared"].append(body)


@router.post("/helpers", status_code=201)
def helper(response: Response, body: Json) -> Row:
    if settings.turnstile_site_key and body.get("bot_check") != "a-good-token":
        raise problem(403, "bot_check_failed" if body.get("bot_check") else "bot_check_missing", "From the server.")
    response.set_cookie("helper", "x", httponly=True, samesite="strict")
    return {"started": True}


@router.delete("/helpers/me", status_code=204)
def forget(response: Response, helper: str | None = Cookie(None)) -> None:
    if not helper:
        raise problem(401, "not_started", "Start helping first.")
    response.delete_cookie("helper")


@router.get("/notifications/key")
def key() -> Row:
    if state["mode"] == "no_messages":
        raise problem(404, "not_set_up", "Invitations are not set up.")
    return {"public_key": "BDd3_hVL9fZi9Ybo2UUzA284WG5FZR30_95YeZJsiApwXKpNcF1rRPF3foIiBHXRdJI2Qhumhf6_LFTeZaNndIo"}


@router.post("/notifications")
def messages_on(body: Json) -> Row:
    state["messages"] = body
    return {"on": True}


@router.patch("/notifications")
def messages_change(body: Json) -> Row:
    if not state["messages"]:
        raise problem(404, "not_on", "Invitations are not turned on for this phone.")
    state["messages"] |= body
    return {"on": True}


@router.delete("/notifications", status_code=204)
def messages_off() -> None:
    state["messages"] = None


@router.post("/tasks/next", response_model=None)
def next_task(helper: str | None = Cookie(None), body: dict[str, str] | None = None) -> Any:
    if not helper:
        raise problem(401, "not_started", "Start helping first.")
    if state["mode"] in ("no_task", "nearby"):
        return Response(status_code=204, headers={"Nothing-Left": "answered-nearby"} if state["mode"] == "nearby" else {})
    if state["active"] and (body or {}).get("leave") != f"clm_{state['claim']}":
        return state["active"]  # like the real one: the number they have, until it is answered or given back
    state["claim"] += 1
    kind = {"whole": "whole_form", "station": "station", "detail": "detail"}.get(state["mode"], "number")
    row = state["claim"] % 9
    claim = f"clm_{state['claim']}"
    fields = [{"field": f, "label": f"Row {i}"} for i, f in enumerate(FIELDS, 1)]
    fields += [{"field": f, "label": text} for f, text in LABELS.items()]
    whole = kind == "whole_form"
    questions = {"number": "What number is written here?", "whole_form": "What is written in each box?", "detail": "What is written here?",
                 "station": "What is the 15-digit polling station code on this form?"}
    reply: Row = {
        "claim_id": claim, "kind": kind, "question": questions[kind], "row_label": "Serial number" if kind == "detail" else None,
        "close_up_url": None if whole else f"/claims/{claim}/image?token=t{row}", "whole_form_url": f"/claims/{claim}/form?token=t",
        "whole_row_url": f"/claims/{claim}/row?token=t{row}" if kind == "number" else None,
        "expires_at": (datetime.now(UTC) + timedelta(seconds=3 if state["mode"] == "short" else 180)).isoformat()}
    struck, state["struck"] = state["struck"], None
    state["active"] = reply | ({"fields": fields} if whole else {})
    return state["active"] | ({"notice": struck} if struck else {})


@router.get("/claims/{claim}/image")
def close_up(claim: str, token: str) -> Response:
    """The small box, or the whole row when the number stands outside its box."""
    row = row_picture(int(token[1:]))
    return jpeg(row if state["mode"] == "outside" else row[:, 1225:1375], 85)


@router.get("/claims/{claim}/row")
def whole_row(claim: str, token: str) -> Response:
    return jpeg(row_picture(int(token[1:])), 85)


@router.get("/claims/{claim}/form")
def claim_form(claim: str) -> Response:
    return photo(2)


@router.post("/claims/{claim}/answer")
def answer(claim: str, body: Json) -> Row:
    busy()
    if state["mode"] == "expired":
        state["mode"], state["active"] = "normal", None
        raise problem(409, "claim_expired", "Time ran out for this one. Please take another.")
    if all(a["claim"] != claim for a in state["answers"]):  # sending the same answer twice is safe
        state["answers"].append({"claim": claim, **body})
    state["active"] = None
    return {"received": True}


@router.post("/claims/{claim}/skip")
def skip(claim: str) -> Row:
    busy()
    state["skips"] += 1
    state["active"] = None
    return {"received": True}


@router.post("/claims/{claim}/flag")
def flag(claim: str, body: Json) -> Row:
    busy()
    if body.get("problem") not in ("wrong_row", "bad_close_up", "wrong_station", "wrong_form", "bad_photo"):
        raise problem(422, "wrong_problem", "Choose what is wrong.")
    state["flags"].append(body["problem"])
    state["active"] = None
    return {"received": True}


@router.get("/staff/sessions")
def staff_sessions() -> None:
    raise problem(401, "sign_in_needed", "Please sign in.")


@router.post("/reviews/next")
def next_review() -> None:
    raise problem(401, "sign_in_needed", "Please sign in.")


