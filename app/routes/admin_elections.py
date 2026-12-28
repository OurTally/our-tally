"""Admin work on elections: confirming a draft, opening it, and deciding on setup changes sent after that."""
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Response
from pydantic import BaseModel, ConfigDict, Field

from app import opening, sampling, settle, storage
from app.db import Row, audit, tx
from app.linking import link_waiting, start_reading
from app.routes.admin_access import Admin, Reason
from app.routes.setup import apply_change, lock_election, newer_change
from app.setup_changes import show_change
from app.tasks import fail
from app.workers import images

router = APIRouter()


class Approval(Reason):
    approve: bool


@router.get("/admin/approvals/{change_id}")
def get_change(change_id: str, admin: Admin) -> Row:
    """Every row of a setup change, with the old and new values."""
    with tx() as c:
        return show_change(c, change_id)


@router.post("/admin/approvals/{change_id}")
def approve(change_id: str, body: Approval, admin: Admin, after: BackgroundTasks) -> Row:
    """Approve or refuse a setup change the service account sent after opening."""
    with tx() as c:
        seen = c.execute("SELECT election_id FROM setup_changes WHERE id = %s", (change_id,)).fetchone()
        if not seen:
            fail(404, "not_found", "No such change.")
        if body.approve:
            lock_election(c, seen["election_id"])  # one approval at a time, so the check for a newer one holds
        change = c.execute("SELECT * FROM setup_changes WHERE id = %s FOR UPDATE", (change_id,)).fetchone()
        assert change
        if change["state"] != "waiting":
            fail(409, "already_decided", "This change was already decided.")
        if body.approve and newer_change(c, change, ("approved",)):
            fail(409, "newer_change_approved", "A newer change to some of the same rows was already approved. Refuse this one.")
        state = "approved" if body.approve else "refused"
        result = apply_change(c, change["election_id"], change["kind"], change["payload"]) if body.approve else None
        c.execute("UPDATE setup_changes SET state = %s, decided_by = %s, reason = %s, decided_at = now() WHERE id = %s",
                  (state, admin["id"], body.reason, change_id))
        audit(c, "admin", f"setup_change_{state}", {
            "change_id": change_id, "election_id": change["election_id"], "kind": change["kind"], "reason": body.reason})
    if body.approve:
        after.add_task(link_waiting, change["election_id"])  # files that arrived before their station was set up
    return {"state": state, "result": result}


Count = Annotated[int, Field(ge=0, le=10_000)]


class Areas(BaseModel):
    model_config = ConfigDict(extra="forbid")
    counties: Count
    constituencies: Count
    wards: Count


class ExpectedAreas(Reason):
    areas: Areas


@router.post("/admin/elections/{election_id}/expected-areas")
def expected_areas(election_id: str, body: ExpectedAreas, admin: Admin) -> Row:
    """How many areas this election covers. Only for one that is not a general election."""
    areas = body.areas.model_dump()
    with tx() as c:
        opening.lock_draft(c, election_id)
        old = opening.expected_areas(c, election_id)
        if areas != old:
            audit(c, "admin", "expected_areas_set", {"election_id": election_id, "old": old, "areas": areas, "reason": body.reason})
    return {"expected_areas": areas}


@router.get("/admin/elections/{election_id}/setup")
def setup(election_id: str, admin: Admin) -> Row:
    """What is loaded, and what is still in the way of opening it."""
    with tx() as c:
        return opening.setup_report(c, election_id)


@router.get("/admin/forms/{form_id}/page", response_class=Response)
def form_page(form_id: str, admin: Admin) -> Response:
    """The first page of a form as a picture. In a draft nothing has made one yet, and phones cannot show a PDF."""
    with tx() as c:
        v = c.execute("""SELECT v.storage_key, v.media_type FROM forms f JOIN form_versions v ON v.id = f.current_version_id
                         WHERE f.id = %s""", (form_id,)).fetchone() or fail(404, "not_found", "There is no such form.")
    try:
        image, _ = images.open_page(storage.get(v["storage_key"]), v["media_type"])
    except images.BadImage:
        fail(404, "no_picture", "This picture cannot be shown.")
    return Response(images.jpeg(image, quality=85), media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})


class Order(Reason):
    seat_id: int = Field(ge=1, lt=2**63)
    list_sha256: str = Field(pattern="^[0-9a-f]{64}$", description="From the list that was looked at")


@router.get("/admin/elections/{election_id}/ballot-order")
def ballot_order(election_id: str, admin: Admin) -> Row:
    """The candidates of every seat, whether an admin confirmed the order, and a real form to compare it with."""
    with tx() as c:
        return {"seats": opening.ballots(c, election_id)}


@router.post("/admin/elections/{election_id}/ballot-order")
def confirm_ballot_order(election_id: str, body: Order, admin: Admin) -> Row:
    """Confirm that the candidates of one seat are in the order printed on its form. In an open election this opens the seat,
    and the forms that waited for it are read."""
    with tx() as c:
        opened = opening.confirm_order(c, election_id, body.seat_id, body.list_sha256, body.reason)
        if opened:
            start_reading(c, [body.seat_id])
    return {"confirmed": True, "open": opened}


class Surplus(Order):
    ballot_order: int = Field(ge=1, le=200)


@router.post("/admin/elections/{election_id}/remove-candidate")
def remove_candidate(election_id: str, body: Surplus, admin: Admin) -> Row:
    """Remove a candidate who is not on the ballot, before the seat opens."""
    with tx() as c:
        opening.remove_candidate(c, election_id, body.seat_id, body.ballot_order, body.list_sha256, body.reason)
    return {"removed": True}


class Open(Reason):
    closed_seats: int = Field(default=0, ge=0, description="How many seats the admin was told stay closed for now")


@router.post("/admin/elections/{election_id}/open")
def open_election(election_id: str, body: Open, admin: Admin) -> Row:
    """Open the election with every seat whose ballot order is confirmed. The others stay closed until theirs is. Any other
    problem stops it."""
    with tx() as c:
        opening.lock_draft(c, election_id)
        report = opening.setup_report(c, election_id)
        closed = {s["seat_id"] for s in report["seats_not_confirmed"]}
        ready = [s["seat_id"] for s in opening.ballots(c, election_id) if s["seat_id"] not in closed]
        if report["problem_count"] > len(closed) or not ready:
            fail(409, "setup_has_errors", f"The setup check found {report['problem_count']} problems. Fix them first.")
        if len(closed) != body.closed_seats:
            fail(409, "seats_not_confirmed", f"The order of candidates is not confirmed for {len(closed)} seats. Look at them again.")
        c.execute("UPDATE elections SET status = 'open', opened_at = now() WHERE id = %s", (election_id,))
        opening.open_seats(c, ready)
        sampling.promise(c, election_id)  # before the first form is read
        start_reading(c, ready, election_id)
        audit(c, "admin", "election_opened", {"election_id": election_id, "loaded": report["loaded"], "seats_open": len(ready),
                                              "seats_closed": len(closed), "reason": body.reason})
    return {"status": "open", "seats_open": len(ready), "seats_closed": len(closed)}


@router.post("/admin/elections/{election_id}/ask-people")
def ask_people(election_id: str, body: Reason, admin: Admin) -> Row:
    """While AI is down: give station forms that wait for it to volunteers. Repeat it until `sent` is 0."""
    with tx() as c:
        if not c.execute("SELECT 1 FROM elections WHERE id = %s AND status = 'open' FOR SHARE", (election_id,)).fetchone():
            fail(409, "not_open_yet", "Forms are read once the election is open.")
        return {"sent": settle.send_to_people(c, election_id, body.reason)}
