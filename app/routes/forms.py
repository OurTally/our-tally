"""Form pages: the numbers, what people marked as wrong, and everything that happened to the form."""

from fastapi import APIRouter

from app import addresses, settle, tasks
from app.db import Conn, Row
from app.remarks import REMARKS, public, remarks_of
from app.routes.reads import public_reads
from app.shown import (
    BEING_CHECKED,
    CONFIRMED,
    COUNTED,
    COUNTS,
    FLAGS,
    PUBLIC_FORM,
    STATION,
    STREAMS,
    being_checked,
    cell,
    one,
    results_of,
    snapshot,
)

router = APIRouter()
reads = public_reads()

# Forms --------------------------------------------------------------------------------------------------------


def find_form(c: Conn, form_id: str) -> Row:
    """The form with its current version. If a reviewer rejected the file, its newest version, and `usable` false."""
    return one(c, "form", f"""
        SELECT f.id, f.election_id, f.seat_id, f.form_type, f.station_id, f.area_id, s.office, v.id AS version,
          v.sha256, v.storage_key, v.media_type, v.source_url, v.fetched_at, v.votes_status, v.details_status, {FLAGS} AS flags,
          v.failed_reason, f.current_version_id IS NOT NULL AS usable, {COUNTED} AS tallied, coalesce({CONFIRMED}, false) AS confirmed
        FROM forms f JOIN seats s ON s.id = f.seat_id JOIN form_versions v ON v.form_id = f.id
        WHERE f.id = %s AND {PUBLIC_FORM} AND (f.current_version_id IS NULL OR v.id = f.current_version_id)
        ORDER BY (SELECT max(fetched_at) FROM sightings WHERE version_id = v.id) DESC NULLS LAST, v.created_at DESC
        LIMIT 1""", (form_id,))


def why_not_usable(failed_reason: str | None) -> str:
    return (failed_reason or "").removeprefix(settle.NOT_USABLE)


@reads.get("/forms/{form_id}")
def form(form_id: str) -> Row:
    with snapshot() as c:
        f = find_form(c, form_id)
        place = {
            "station": c.execute(f"SELECT {STATION}, {STREAMS} FROM stations st WHERE id = %s",
                                 (f["station_id"],)).fetchone(),
            "area": c.execute("SELECT id, kind, code, name FROM areas WHERE id = %s", (f["area_id"],)).fetchone()}
        names = c.execute("SELECT ballot_order, name, party FROM candidates WHERE seat_id = %s ORDER BY ballot_order",
                          (f["seat_id"],)).fetchall()
        address = addresses.form(c, form_id)
        settled = results_of(c, [f["version"]])[f["version"]]
        said = remarks_of(c, [f["version"]]).get(f["version"])
        read = c.execute("""SELECT DISTINCT field FROM reading_values x JOIN readings r ON r.id = x.reading_id
                            WHERE r.version_id = %s""", (f["version"],)).fetchall()
        marks = marks_on(c, f)
        asked = [r["state"] for r in c.execute(f"SELECT state FROM tasks t WHERE version_id = %s AND kind <> 'detail' AND {settle.LIVE}", (f["version"],))]
        compared = c.execute("SELECT 1 FROM derived_rows WHERE version_id = %s LIMIT 1", (f["version"],)).fetchone() is not None
        # How many people gave the answer that was accepted, counted the way app/settle.py counts them.
        agreed = {r["id"]: r["people"] for r in c.execute(
            f"""SELECT t.id, count(k.id) AS people FROM tasks t LEFT JOIN counted_answers k ON k.task_id = t.id
                  AND {tasks.same('k.answer')} = {tasks.same('t.result')} WHERE t.id = ANY(%s) GROUP BY t.id""",
            ([r["task_id"] for r in settled.values() if r["settled_by"] == "people"],))}

    def with_people(field: str) -> Row:
        r = settled.get(field)
        return cell(r) | ({"people": agreed.get(r["task_id"]) if r["settled_by"] == "people" else None} if r else {})

    details = {x for x in [*settled, *(r["field"] for r in read)] if x != REMARKS and (x == "serial_number" or x.startswith("detail_"))}
    votes = [{"candidate": (key := f"candidate_{n['ballot_order']}"), "name": n["name"], "party": n["party"],
              **with_people(key)} for n in names]
    return {
        **{k: f[k] for k in ("id", "election_id", "version", "seat_id", "form_type", "tallied", "confirmed", "details_status",
                             "flags", "source_url", "fetched_at")}, **place,
        "seat": f["office"], "address": address, "votes": votes, "total_valid_votes": with_people("total"),
        "votes_status": f["votes_status"] if f["usable"] else "not_usable",
        "not_usable_reason": None if f["usable"] else why_not_usable(f["failed_reason"]),
        "counts": {k: with_people(k) for k in COUNTS},
        "details": {k: cell(settled.get(k)) for k in sorted(details)},
        "image": {"url": f"/files/{f['storage_key']}", "sha256": f["sha256"], "media_type": f["media_type"]},
        "with_reviewer": f["votes_status"] == "needs_people" and "open" not in asked,  # nothing left for volunteers
        "marks": marks, "remarks": public(said),
        "compared": compared,  # a ward or constituency form that was read: its rows are at /forms/{id}/comparison
    }


def marks_on(c: Conn, f: Row) -> list[Row]:
    """What people marked as wrong on this version, and what came of it. Never the notes or who sent them."""
    rows = c.execute(
        """SELECT t.id, t.field, t.state, t.result, t.closed_at, m.problem, m.count, fix.reason AS fixed,
             EXISTS (SELECT 1 FROM proposed_results WHERE task_id = t.id) AS waiting,
             (SELECT reason FROM review_cases WHERE task_id = t.id AND decided_at IS NOT NULL
              ORDER BY decided_at DESC LIMIT 1) AS reviewer_reason,
             (SELECT code FROM stations WHERE id = %(station)s) AS station_code
           FROM tasks t JOIN LATERAL (SELECT mode() WITHIN GROUP (ORDER BY problem) AS problem, count(*) AS count
             FROM reports WHERE task_id = t.id HAVING count(*) > 0) m ON true
           LEFT JOIN LATERAL (SELECT reason FROM corrections x WHERE x.version_id = t.version_id
             AND (x.task_id = t.id OR ((x.field = t.field OR t.kind = 'whole_form')
               AND x.at BETWEEN t.created_at AND t.closed_at))
             ORDER BY x.at DESC LIMIT 1) fix ON true
           WHERE t.version_id = %(version)s ORDER BY t.created_at, t.id""",
        {"version": f["version"], "station": f["station_id"]}).fetchall()
    marks = [_mark(f, r) for r in rows]
    for r in c.execute("""SELECT field, mode() WITHIN GROUP (ORDER BY problem) AS problem, count(*) AS count FROM reports
                          WHERE version_id = %s AND task_id IS NULL GROUP BY field ORDER BY field""", (f["version"],)):
        # Marks that opened no task join the last one on the same field, or wait like a new one.
        same = next((m for m in reversed(marks) if m["field"] == r["field"]), None)
        if same:
            same["count"] += r["count"]
        else:
            marks.append(_mark(f, {**r, "state": "open" if f["usable"] else "cancelled", "result": None, "closed_at": None,
                                   "reviewer_reason": None, "fixed": None, "waiting": False, "station_code": None}))
    if f["usable"] and being_checked(c, [f["version"]]):
        for m in marks:
            m["reason"] = None
    return marks


def _mark(f: Row, t: Row) -> Row:
    reason = t["reviewer_reason"]
    station = (t["result"] or {}).get("station", {}).get("as_written")
    if t["state"] in ("open", "reviewer"):
        outcome, reason = "with_reviewer" if t["state"] == "reviewer" else "checking", None
    elif not f["usable"] and (t["state"] == "cancelled" or t["result"] is None):
        outcome, reason = "not_usable", why_not_usable(f["failed_reason"])
    elif t["state"] == "cancelled" or t["waiting"]:  # taken over, read again, or decided but not counted yet
        outcome, reason = "checking", None
    elif t["fixed"] or (station and station != t["station_code"]):
        outcome, reason = "corrected", t["fixed"] or reason
    else:
        outcome = "confirmed"
    decided = outcome not in ("checking", "with_reviewer")
    return {"problem": t["problem"], "field": t["field"], "count": t["count"], "outcome": outcome, "reason": reason,
            "decided_at": t["closed_at"] if decided else None}


@reads.get("/forms/{form_id}/history")
def history(form_id: str) -> Row:
    """Every file, reading and correction, oldest first."""
    with snapshot() as c:
        one(c, "form", f"SELECT 1 FROM forms f WHERE id = %s AND {PUBLIC_FORM}", (form_id,))
        versions = c.execute("SELECT * FROM form_versions WHERE form_id = %s ORDER BY created_at, id",
                             (form_id,)).fetchall()
        ids = [v["id"] for v in versions]
        settled = results_of(c, ids)
        events = [_file_event(v, n) for n, v in enumerate(versions)]
        events += _readings(c, ids, settled) + _decisions(c, ids, settled)
    return {"items": sorted(events, key=lambda e: e["at"])}


def _file_event(v: Row, n: int) -> Row:
    return {"at": v["created_at"], "kind": "file", "version": v["id"], "sha256": v["sha256"],
            "source_url": v["source_url"], "fetched_at": v["fetched_at"], "image_url": f"/files/{v['storage_key']}",
            "text": "IEBC published a different file for this form." if n else "We received this form."}


def _readings(c: Conn, ids: list[str], settled: dict[str, dict[str, Row]]) -> list[Row]:
    said = remarks_of(c, ids)
    # A second look asked for by a mark is for staff only, so it is left out.
    rows = c.execute(
        """SELECT r.version_id, r.pass, r.created_at, jsonb_object_agg(x.field, jsonb_build_object(
             'as_written', x.as_written, 'value', x.value, 'mark', x.mark)) AS cells
           FROM readings r JOIN reading_values x ON x.reading_id = r.id
           WHERE r.version_id = ANY(%s) AND NOT (r.pass = 'second_pass' AND EXISTS (SELECT 1 FROM reports
             WHERE version_id = r.version_id AND at <= r.created_at)) GROUP BY r.id""", (ids,)).fetchall()
    return [{"at": r["created_at"], "kind": "reading", "version": r["version_id"],
             "text": {"ocr": "Software read the printed parts.", "remarks": "AI read the officer's remarks."}.get(r["pass"], "AI read this form."),
             "remarks": r["cells"][REMARKS]["as_written"] or None if REMARKS in r["cells"] and r["version_id"] in said else None,
             "values": {f: v if f in settled[r["version_id"]] else BEING_CHECKED for f, v in r["cells"].items() if f != REMARKS}}
            for r in rows]


BY = {"ai": "AI readings agreed", "people": "Decided by people", "reviewer": "Decided by a reviewer",
      "iebc": "Taken from IEBC's constituency form"}


def _decisions(c: Conn, ids: list[str], settled: dict[str, dict[str, Row]]) -> list[Row]:
    unsure = being_checked(c, ids)
    events: list[Row] = [
        {"at": r["settled_at"], "kind": "settled", "version": v, "field": f, "text": f"{BY[r['settled_by']]}.",
         "values": {f: cell(r)}} for v, fields in settled.items() for f, r in fields.items()]
    for r in c.execute("SELECT * FROM corrections WHERE version_id = ANY(%s)", (ids,)):
        if r["field"] in settled[r["version_id"]]:
            events.append({"at": r["at"], "kind": "correction", "version": r["version_id"], "field": r["field"],
                           "text": "Corrected." if r["decided_by"] == "ai" else f"Corrected. {BY.get(r['decided_by'], BY['reviewer'])}.",
                           "old": r["old"], "new": r["new"],
                           "reason": None if r["version_id"] in unsure else r["reason"]})
    for r in c.execute("""SELECT at, detail FROM audit_log WHERE action = 'form_not_usable'
                          AND detail->>'version_id' = ANY(%s)""", (ids,)):
        events.append({"at": r["at"], "kind": "not_usable", "version": r["detail"]["version_id"],
                       "text": "A reviewer decided this file cannot be used. It is not counted.",
                       "reason": r["detail"].get("reason")})
    for r in c.execute("""SELECT at, detail FROM audit_log WHERE action = 'form_retallied'
                          AND detail->>'version_id' = ANY(%s)""", (ids,)):
        events.append({"at": r["at"], "kind": "retallied", "version": r["detail"]["version_id"],
                       "text": "We tallied this form again from the start.", "reason": r["detail"]["reason"]})
    return events


router.include_router(reads)
