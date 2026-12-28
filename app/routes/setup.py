"""Election setup, matched by IEBC code. Batches are checked and saved with a few set-based queries.
While an election is a draft, changes apply at once. Once it is open they wait for an admin."""
import hashlib
import json
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Body, Depends, Path, Response
from psycopg.types.json import Jsonb

from app import opening, settle
from app.auth import require_scope
from app.db import Conn, Row, audit, tx
from app.errors import Problem
from app.linking import link_waiting
from app.setup_kinds import KINDS, SAVED, check_shape, read_election, read_rows, refuse_rows

router = APIRouter()
Client = Annotated[str, Depends(require_scope("setup:write"))]
ElectionId = Annotated[str, Path(pattern="^[a-z0-9-]{3,60}$")]


def _save_election(c: Conn, election_id: str, item: Row) -> list[Row]:
    done = c.execute(
        f"""INSERT INTO elections AS t (id, name, held_on) VALUES (%(e)s, %(name)s, %(held_on)s)
            ON CONFLICT (id) DO UPDATE SET name = excluded.name, held_on = excluded.held_on
            WHERE (t.name, t.held_on) IS DISTINCT FROM (excluded.name, excluded.held_on) {SAVED}""",
        {"e": election_id, **item}).fetchall()
    c.execute("""INSERT INTO areas (election_id, kind, code, name) VALUES (%s, 'country', '000', 'Kenya')
                 ON CONFLICT DO NOTHING""", (election_id,))
    return done


def _save_rows(c: Conn, election_id: str, kind: str, payload: Any) -> list[Row]:
    spec, (good, bad) = KINDS[kind], read_rows(kind, payload)
    args = {"e": election_id, "rows": Jsonb([{"row": n, **r} for n, r in good.items()])}
    found = f"""WITH x AS (SELECT * FROM jsonb_to_recordset(%(rows)s) AS x (row int, {spec.columns})),
                found AS ({spec.find})"""
    bad += c.execute(f"{found} SELECT row, problem AS reason FROM found WHERE problem IS NOT NULL", args).fetchall()
    refuse_rows(sorted(bad, key=lambda b: b["row"]))
    return c.execute(f"{found} {spec.save}", args).fetchall()


def lock_election(c: Conn, election_id: str) -> Row | None:
    election = c.execute("SELECT status FROM elections WHERE id = %s FOR UPDATE", (election_id,)).fetchone()
    if election and election["status"] == "closed":
        raise Problem(409, "election_closed", "This election is closed.")
    return election


def apply_change(c: Conn, election_id: str, kind: str, payload: Any) -> Row:
    """Save one batch, all or nothing. Used directly for drafts, and by the admin route for an approved change."""
    # Uploads share this lock, so no form can arrive between the checks and the save.
    election = lock_election(c, election_id)
    draft = election is not None and election["status"] == "draft"
    confirmed = {s["seat_id"] for s in opening.ballots(c, election_id) if s["confirmed"]} if draft and kind == "candidates" else set()
    if kind == "election":
        done, sent = _save_election(c, election_id, read_election(payload)), 1
    else:
        done = _save_rows(c, election_id, kind, payload)
        sent = len(payload)
    added = sum(r["added"] for r in done)
    counts: Row = {"added": added, "changed": len(done) - added, "unchanged": sent - len(done)}
    if done:
        digest = hashlib.sha256(json.dumps(check_shape(kind, payload), sort_keys=True).encode()).hexdigest()
        detail = {"election_id": election_id, "kind": kind, **counts, "batch_sha256": digest}
        if election and not draft:  # anyone can see exactly what moved after opening
            detail["rows"] = [{"before": r["before"], "after": r["after"]} for r in done]
        if kind == "polling-stations":
            voters = [r["after"]["id"] for r in done
                      if r["before"] and r["before"]["registered_voters"] != r["after"]["registered_voters"]]
            settle.register_changed(c, *voters)  # a counted form may now have more votes than voters
        if kind == "candidates":
            opening.order_changed(c, election_id, {r["after"]["seat_id"] for r in done}, confirmed)
        audit(c, "election setup", "setup_saved", detail)
    return counts


def _receive(election_id: str, kind: str, payload: Any, sent_by: str, response: Response) -> Row:
    with tx() as c:
        election = lock_election(c, election_id)
        if not election and kind != "election":
            raise Problem(404, "unknown_election", "Create the election first.")
        if not election or election["status"] == "draft":
            return apply_change(c, election_id, kind, payload)
        if (same := _nothing_new(c, election_id, kind, payload)) is not None:
            return same
        response.status_code = 202
        return {"change_id": _wait_for_admin(c, election_id, kind, payload, sent_by), "status": "waiting"}


def _nothing_new(c: Conn, election_id: str, kind: str, payload: Any) -> Row | None:
    """The usual counts if this batch would change nothing, so that no admin has to look at it. Tried, then undone."""
    clean = check_shape(kind, payload)
    try:
        with c.transaction(force_rollback=True):
            done = _save_election(c, election_id, clean) if kind == "election" else _save_rows(c, election_id, kind, clean)
    except Problem:  # it may need another change that is still waiting
        return None
    return None if done else {"added": 0, "changed": 0, "unchanged": 1 if kind == "election" else len(clean)}


def _wait_for_admin(c: Conn, election_id: str, kind: str, payload: Any, sent_by: str) -> str:
    clean = check_shape(kind, payload)
    change = c.execute(  # sending the same batch again finds the one already waiting
        """SELECT * FROM setup_changes WHERE election_id = %s AND kind = %s AND state = 'waiting' AND payload = %s
           ORDER BY created_at DESC LIMIT 1""", (election_id, kind, Jsonb(clean))).fetchone()
    if not change or newer_change(c, change, ("waiting", "approved")):
        change = c.execute(  # the time is taken here, while the election is locked, so it says which one is newer
            """INSERT INTO setup_changes (election_id, kind, payload, sent_by, created_at) VALUES (%s, %s, %s, %s, clock_timestamp())
               RETURNING id""", (election_id, kind, Jsonb(clean), sent_by)).fetchone()
        assert change
        audit(c, "service account", "setup_change_waiting",
              {"election_id": election_id, "kind": kind, "change_id": change["id"]})
    return str(change["id"])


def newer_change(c: Conn, change: Row, states: tuple[str, ...]) -> bool:
    """Was a change to one of the same rows sent after this one? The election must be locked."""
    def keys(payload: Any) -> set[tuple[Any, ...]]:
        return {tuple(r[k] for k in KINDS[change["kind"]].key) for r in payload} if change["kind"] in KINDS else {()}

    mine = keys(change["payload"])
    later = c.execute("""SELECT payload FROM setup_changes WHERE election_id = %s AND kind = %s AND created_at > %s
                         AND state = ANY(%s)""", (change["election_id"], change["kind"], change["created_at"], list(states)))
    return any(mine & keys(r["payload"]) for r in later)


def _put(kind: str) -> Callable[..., Row]:
    def put(
        election_id: ElectionId, body: Annotated[Any, Body()], client: Client, response: Response, after: BackgroundTasks
    ) -> Row:
        reply = _receive(election_id, kind, body, client, response)
        if kind in ("polling-stations", "seats", "candidates") and reply.get("added"):
            after.add_task(link_waiting, election_id)  # files that arrived before their station was set up
        return reply

    return put


router.put("/elections/{election_id}", name="put_election")(_put("election"))
for _kind in KINDS:
    router.put(f"/elections/{{election_id}}/{_kind}", name=f"put_{_kind}")(_put(_kind))


@router.get("/elections/{election_id}/setup")
def get_setup(election_id: ElectionId, client: Client) -> Row:
    with tx() as c:
        return opening.setup_report(c, election_id)
