"""Complete sets of public results: `python -m app.snapshots ELECTION`.

Every file of a set is read from the database at one moment and stored under results/{election}/{time}/. Only then does
results/{election}/latest.json point to it, so a reader never sees half a set. verify/verify.py checks a set without
using any of this code: change the files here and that has to change too."""
import hashlib
import json
import logging
import sys
import tempfile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC
from itertools import groupby
from operator import itemgetter
from pathlib import Path
from typing import Any

from botocore.exceptions import ClientError

from app import rule_files, storage
from app.db import Conn, Row, pool, tx
from app.jobs import CHORE, queue
from app.shown import (
    BEING_CHECKED,
    COUNTS,
    FIELD_HIDDEN,
    FLAGS,
    OPEN_SEAT,
    PUBLIC_FORM,
    SLOTS,
    being_checked,
    results_of,
    snapshot,
)
from app.shown_log import drafts_in, published
from app.totals import totals

RULE_SETTINGS = ["answers_needed", "max_answers", "reviewers_needed", "flags_needed"]
LOG = "audit.jsonl"
log = logging.getLogger("ourtally.snapshots")
NO_HASH = "0" * 64

CANDIDATES = f"""SELECT s.id AS seat_id, s.office::text, s.station_form_type AS form_type,
    jsonb_build_object('kind', a.kind, 'code', a.code, 'name', a.name) AS area,
    coalesce((SELECT jsonb_agg(jsonb_build_object('candidate', 'candidate_' || ballot_order, 'name', name, 'party', party)
      ORDER BY ballot_order) FROM candidates WHERE seat_id = s.id), '[]') AS candidates
  FROM seats s JOIN areas a ON a.id = s.area_id WHERE s.election_id = %(e)s AND {OPEN_SEAT} ORDER BY s.id"""
REGISTER = """SELECT st.code, st.centre_name AS name, st.stream, st.registered_voters, w.name AS ward,
    co.name AS constituency, cy.name AS county
  FROM stations st JOIN areas w ON w.id = st.ward_id JOIN areas co ON co.id = w.parent_id
  JOIN areas cy ON cy.id = co.parent_id WHERE st.election_id = %(e)s ORDER BY st.code"""
FLAG_ROWS = f"""SELECT * FROM (SELECT f.seat_id, f.form_type, st.code AS station_code, a.code AS area_code, f.id AS form_id,
    v.id AS version_id, {FLAGS} AS flags
  FROM forms f JOIN form_versions v ON v.id = f.current_version_id LEFT JOIN stations st ON st.id = f.station_id
  LEFT JOIN areas a ON a.id = f.area_id WHERE f.election_id = %(e)s AND {PUBLIC_FORM} AND v.flags <> '{{}}') x
  WHERE flags <> '{{}}' ORDER BY seat_id, form_type, station_code, area_code"""
# One row for every form each station should have, also when it is missing.
STATION_ROWS = f"""WITH {SLOTS}
  SELECT s.office::text, slot.seat_id, st.code AS station_code, slot.form_id, slot.version_id, v.sha256, v.source_url,
    v.fetched_at, slot.counted AS tallied, slot.state = 'confirmed' AS confirmed, coalesce({FLAGS}, '{{}}') AS flags,
    v.over_approved IS NOT NULL AS approved_by_reviewer, -- not the figures: some may still be being checked
    coalesce(slot.votes_status::text, CASE WHEN slot.form_id IS NULL THEN 'missing' ELSE 'not_usable' END) AS votes_status,
    coalesce((SELECT jsonb_object_agg(r.field, jsonb_build_object('as_written', r.as_written, 'value', r.value,
      'mark', r.mark, 'settled_by', r.settled_by, 'answers_needed', r.answers_needed, 'under_review', r.under_review))
      FROM field_results r WHERE r.version_id = slot.version_id AND NOT {FIELD_HIDDEN}), '{{}}') AS settled
  FROM slot JOIN seats s ON s.id = slot.seat_id JOIN stations st ON st.id = slot.station_id
  LEFT JOIN form_versions v ON v.id = slot.version_id LEFT JOIN forms f ON f.id = slot.form_id ORDER BY s.office, slot.seat_id, st.code"""
LOG_ROWS = """SELECT seq, to_char(at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') AS at, actor, action, detail,
    detail::text AS detail_text, prev_hash, hash FROM audit_log WHERE seq > %s ORDER BY seq"""


@contextmanager
def _alone(election_id: str) -> Iterator[Conn | None]:
    """One run at a time for each election. None: another one is busy. The lock is on a connection of its own, outside
    any transaction, because writing and storing a set can take minutes and the database ends a transaction that waits."""
    pool.open()
    with pool.connection() as c:
        c.autocommit = True
        found = c.execute("SELECT pg_try_advisory_lock(7002, hashtext(%s)) AS mine", (election_id,)).fetchone()
        mine = found is not None and found["mine"]
        try:
            yield c if mine else None
        finally:
            if mine:
                c.execute("SELECT pg_advisory_unlock(7002, hashtext(%s))", (election_id,))
            c.autocommit = False


def publish(election_id: str) -> str | None:
    """Write a new set and return its folder name. Safe to call often. None: nothing was written, because the results
    are the same as in the latest set, or because another run is busy with this election."""
    with _alone(election_id) as lock, tempfile.TemporaryDirectory() as folder:
        if lock is None:
            return None
        before = _latest(election_id)
        with snapshot() as c:
            election = c.execute("SELECT id, name, held_on, status::text, now() AS at FROM elections WHERE id = %s"
                                 " AND status <> 'draft'", (election_id,)).fetchone()  # fmt: skip
            if election is None:
                raise LookupError(f"There is no public election {election_id}.")
            at = election.pop("at")
            files = _write_results(c, election, Path(folder))
            if before and files == {name: x for name, x in before["files"].items() if name != LOG}:
                return None
            log = _write_log(c, before, Path(folder), files)
        name: str = at.astimezone(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
        manifest = {"election": election_id, "snapshot": name, "at": at, "official": False, "status": election["status"],
                    "previous": before["snapshot"] if before else None, "audit": log, "files": files}  # fmt: skip
        lock.execute("SELECT 1")  # fails if this connection, and the lock with it, was lost meanwhile
        _store(election_id, name, manifest, Path(folder))
    return name


@queue.periodic(cron="*/15 * * * *", periodic_id="publish_results")
@queue.task(name="publish_results", priority=CHORE, queue="preprocess", queueing_lock="publish_results", lock="publish_results")
def publish_results(timestamp: int) -> None:
    """A new set for every open election, and for a closed one whose last changes are not in a set yet. Trouble with one
    election does not stop the others."""
    with tx() as c:
        found = c.execute("SELECT id, status::text FROM elections WHERE status <> 'draft' ORDER BY id").fetchall()
    failed = []
    for e in found:
        try:
            if e["status"] == "closed" and _is_final(e["id"]):
                continue
            log.info("results of %s: %s", e["id"], publish(e["id"]) or "nothing new")
        except Exception:
            log.exception("could not publish the results of %s", e["id"])
            failed.append(e["id"])
    if failed:
        raise RuntimeError(f"not published: {', '.join(failed)}")


def _is_final(election_id: str) -> bool:
    """True when the latest set was made after closing and no form changed since. Checks can still end after closing."""
    last = _latest(election_id)
    if last is None or last.get("status") != "closed":
        return False
    with tx() as c:
        return c.execute("""SELECT 1 FROM audit_log l JOIN form_versions v ON v.id = l.detail->>'version_id'
                            JOIN forms f ON f.id = v.form_id WHERE l.seq > %s AND f.election_id = %s LIMIT 1""",
                         (last["audit"]["seq"], election_id)).fetchone() is None


def _latest(election_id: str) -> Row | None:
    """The manifest of the latest set. A damaged one stops everything: a person has to look."""
    try:
        pointer = json.loads(storage.get(f"results/{election_id}/latest.json"))
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") in ("NoSuchKey", "404"):
            return None
        raise
    data = storage.get(f"results/{election_id}/{pointer['snapshot']}/manifest.json")
    if storage.sha256(data) != pointer["manifest_sha256"]:
        raise RuntimeError(f"The latest manifest of {election_id} was changed after it was published.")
    manifest: Row = json.loads(data)
    return manifest


def _store(election_id: str, name: str, manifest: Row, folder: Path) -> None:
    place = f"results/{election_id}"
    for file in manifest["files"]:
        kind = "application/json" if file.endswith(".json") else "application/x-ndjson"
        storage.put(f"{place}/{name}/{file}", (folder / file).read_bytes(), kind)
    data = _json(manifest)
    storage.put(f"{place}/{name}/manifest.json", data, "application/json")
    pointer = {"election": election_id, "snapshot": name, "manifest_sha256": storage.sha256(data)}
    storage.put(f"{place}/latest.json", _json(pointer), "application/json")


# The files ----------------------------------------------------------------------------------------------------


def _json(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, default=lambda x: x.isoformat()).encode() + b"\n"


def _write(folder: Path, name: str, rows: Iterable[Any]) -> Row:
    """One JSON value on each line."""
    (folder / name).parent.mkdir(exist_ok=True)
    digest, size = hashlib.sha256(), 0
    with (folder / name).open("wb") as f:
        for line in map(_json, rows):
            f.write(line)
            digest.update(line)
            size += len(line)
    return {"sha256": digest.hexdigest(), "bytes": size}


def _write_results(c: Conn, election: Row, folder: Path) -> Row:
    args = {"e": election["id"], "seat": None, "area": None, "office": None}
    seats = c.execute(CANDIDATES, args).fetchall()
    settings = c.execute("SELECT key, value FROM settings WHERE key = ANY(%s)", (RULE_SETTINGS,)).fetchall()
    rules = {"settings": {r["key"]: r["value"] for r in settings},
             "code_sha256": rule_files.hashes()}
    files = {
        "totals.json": _write(folder, "totals.json", [{"election": election, "seats": totals(c, election["id"])}]),
        "candidates.json": _write(folder, "candidates.json", [seats]),
        "flags.json": _write(folder, "flags.json", [c.execute(FLAG_ROWS, args).fetchall()]),
        "rules.json": _write(folder, "rules.json", [rules]),
        "register.jsonl": _write(folder, "register.jsonl", c.execute(REGISTER, args)),
    }
    fields = {s["seat_id"]: [*(x["candidate"] for x in s["candidates"]), "total", *COUNTS] for s in seats}
    with c.cursor("station_rows") as rows:
        rows.itersize = 2000
        rows.execute(STATION_ROWS, args)
        for office, group in groupby(rows, key=itemgetter("office")):
            name = f"stations/{office}.jsonl"
            files[name] = _write(folder, name, (_station_row(r, fields[r["seat_id"]]) for r in group))
    return files


def _station_row(row: Row, fields: list[str]) -> Row:
    """A number with no accepted answer is only ever shown as being checked."""
    settled = row.pop("settled")
    return {**row, "fields": {f: settled.get(f, BEING_CHECKED) for f in fields} if row["version_id"] else {}}


def _write_log(c: Conn, before: Row | None, folder: Path, files: Row) -> Row:
    """The change log since the latest set, so that the sets together hold all of it."""
    seq, old = (before["audit"]["seq"], before["audit"]["hash"]) if before else (0, NO_HASH)
    kept = c.execute("SELECT 1 FROM audit_log WHERE seq = %s AND hash = %s", (seq, old)).fetchone()
    if seq and not kept:
        raise RuntimeError("The change log no longer holds the last row that was published. Nothing was written.")
    head = c.execute("SELECT seq, hash FROM audit_log ORDER BY seq DESC LIMIT 1").fetchone()
    files[LOG] = _write(folder, LOG, _log_rows(c, seq))
    return {"after_seq": seq, "after_hash": old, **(head or {"seq": 0, "hash": NO_HASH})}


def _log_rows(c: Conn, after: int) -> Iterator[Row]:
    """`detail_text` is exactly what was hashed. It is left out while it holds a number still being checked."""
    with c.cursor("log_rows") as cursor:
        cursor.execute(LOG_ROWS, (after,))
        while rows := cursor.fetchmany(2000):
            # `published` looks only at marks and reasons. Most rows have neither, and asking about their forms takes minutes.
            versions = list({v for r in rows if ('"mark"' in r["detail_text"] or '"reason"' in r["detail_text"])
                             and isinstance(v := r["detail"].get("version_id"), str)})
            settled, unsure, drafts = results_of(c, versions), being_checked(c, versions), drafts_in(c, rows)
            for r in rows:
                shown = published(r, settled, unsure, drafts)
                detail = r.pop("detail")
                yield r if shown == detail else {**r, "detail_text": None, "detail": shown}


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: python -m app.snapshots ELECTION")
    print(publish(sys.argv[1]) or "Nothing written: the results have not changed, or another run is busy.")
