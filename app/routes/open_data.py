"""Data for anyone who wants to check our work: stored sets, a spreadsheet file, the change log and the original files."""
import json
import re
from collections.abc import Iterator
from tempfile import SpooledTemporaryFile
from threading import BoundedSemaphore
from typing import IO

from botocore.exceptions import ClientError
from fastapi import APIRouter, Response
from fastapi.responses import StreamingResponse

from app import storage
from app.config import settings
from app.db import Row
from app.errors import Problem
from app.remarks import READ
from app.routes.forms import find_form
from app.routes.reads import FRESH, Id, Limit, counted, public_reads
from app.shown import (
    COUNTS,
    FIELD_HIDDEN,
    FLAGS,
    SLOTS,
    being_checked,
    election_exists,
    missing,
    page,
    results_of,
    snapshot,
)
from app.shown_log import drafts_in, published

router = APIRouter()
reads = public_reads()


@reads.get("/snapshots/latest")
def latest() -> Row:
    """Where to find the newest stored set of each election. verify/verify.py checks a set from its `results_url`."""
    with snapshot() as c:
        found = c.execute("SELECT id, name, held_on, status FROM elections WHERE status <> 'draft' ORDER BY id").fetchall()
        head = c.execute("SELECT seq, hash FROM audit_log ORDER BY seq DESC LIMIT 1").fetchone()
    for e in found:
        e |= {"snapshot": None, "manifest_sha256": None, "results_url": f"/files/results/{e['id']}"}
        try:
            pointer = json.loads(storage.get(f"results/{e['id']}/latest.json"))
            e |= {k: pointer[k] for k in ("snapshot", "manifest_sha256")}
        except ClientError as x:
            if x.response.get("Error", {}).get("Code") not in ("NoSuchKey", "404"):
                raise Problem(503, "storage_unavailable", "The results cannot be loaded now. Try again soon.") from x
    return {"official": False, "elections": found, "audit_head": head}


def safe(column: str) -> str:
    """SQL that stops a spreadsheet from running text that starts like a formula. Plain dashes and digits stay."""
    risky = rf"{column} ~ '^[-=+@\t\r＝＋－＠]' AND {column} !~ '^-*[0-9]*$'"
    return f"CASE WHEN {risky} THEN chr(39) || {column} ELSE {column} END"


CSV_ROWS = f"""WITH {SLOTS}
  SELECT s.office, a.code AS seat_area_code, st.code AS station_code, {safe('st.centre_name')} AS station_name,
    st.registered_voters AS register_voters, s.station_form_type AS form_type, slot.form_id, slot.version_id, v.sha256,
    {safe('v.source_url')} AS source_url,
    coalesce(slot.votes_status::text, CASE WHEN slot.form_id IS NULL THEN 'missing' ELSE 'not_usable' END) AS votes_status,
    slot.counted AS tallied, slot.state = 'confirmed' AS confirmed, array_to_string({FLAGS}, ' ') AS flags, x.field, {safe('x.name')} AS candidate, r.value,
    {safe('r.as_written')} AS as_written,
    CASE WHEN x.field IS NOT NULL THEN coalesce(r.mark::text, 'being_checked') END AS mark, r.settled_by, r.under_review,
    {safe('m.as_written')} AS officer_remarks, m.mark AS officer_remarks_mark
  FROM slot JOIN seats s ON s.id = slot.seat_id JOIN areas a ON a.id = s.area_id JOIN stations st ON st.id = slot.station_id
  LEFT JOIN form_versions v ON v.id = slot.version_id LEFT JOIN forms f ON f.id = slot.form_id LEFT JOIN {READ} m ON true
  LEFT JOIN LATERAL (SELECT 'candidate_' || ballot_order AS field, name, ballot_order AS n FROM candidates
      WHERE seat_id = s.id UNION ALL SELECT field, NULL, 1000 + n FROM unnest(%(fields)s::text[]) WITH ORDINALITY o (field, n)
    ) x ON slot.version_id IS NOT NULL
  LEFT JOIN field_results r ON r.version_id = slot.version_id AND r.field = x.field AND NOT {FIELD_HIDDEN}
  ORDER BY s.id, st.code, x.n"""
EXPORTS = BoundedSemaphore(2)  # each one reads the whole election


def write_csv(election_id: str) -> IO[bytes]:
    """The whole file is made first, so a slow reader does not keep a database connection busy."""
    args = {"e": election_id, "seat": None, "area": None, "office": None, "fields": ["total", *COUNTS]}
    out = SpooledTemporaryFile(max_size=4_000_000)  # noqa: SIM115 - parts_of closes it
    with snapshot() as c, c.cursor() as cur:
        election_exists(c, election_id)
        with cur.copy(f"COPY ({CSV_ROWS}) TO STDOUT WITH (FORMAT csv, HEADER)", args) as rows:
            for part in rows:
                out.write(part)
    out.seek(0)
    return out


def parts_of(file: IO[bytes]) -> Iterator[bytes]:
    with file:
        while part := file.read(65536):
            yield part


@router.get("/exports/{election_id}.csv", response_class=StreamingResponse, dependencies=[counted("export")])
def export(election_id: str) -> StreamingResponse:
    if not EXPORTS.acquire(blocking=False):
        raise Problem(503, "busy", "Other people are downloading now. Try again in a minute.", {"Retry-After": "60"})
    try:
        file = write_csv(election_id)
    finally:
        EXPORTS.release()
    return StreamingResponse(parts_of(file), media_type="text/csv; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="ourtally-{election_id}.csv"', "Cache-Control": FRESH})


# The change log -----------------------------------------------------------------------------------------------


@reads.get("/audit")
def audit_rows(after: Id = 0, limit: Limit = 200) -> Row:
    """`detail_text` is exactly what was hashed: sha256 of seq|at|actor|action|detail_text|prev_hash.
    A row that holds a number still being checked, or is about a draft election, comes without it, and can be verified later."""
    with snapshot() as c:
        rows = c.execute(
            """SELECT seq, to_char(at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') AS at, actor, action, detail,
                 detail::text AS detail_text, prev_hash, hash FROM audit_log WHERE seq > %s ORDER BY seq LIMIT %s""",
            (after, limit + 1)).fetchall()
        versions = [v for r in rows if isinstance(v := r["detail"].get("version_id"), str)]
        settled, unsure = results_of(c, versions), being_checked(c, versions)
        drafts = drafts_in(c, rows)
    for r in rows:
        shown = published(r, settled, unsure, drafts)
        r["hidden"] = shown != r["detail"]
        if r["hidden"]:
            r["detail"], r["detail_text"] = shown, None
    return page(rows, limit, "seq")


# Files --------------------------------------------------------------------------------------------------------

PUBLIC_FILE = re.compile(r"originals/[0-9a-f]{64}\.(?:jpg|png|pdf)|derived(?:/[\w-][\w.-]*)+\.(?:jpg|png)", re.ASCII)
# The stored sets of app/snapshots.py. A set never changes; only latest.json does.
SET_FILE = re.compile(r"results/[a-z0-9-]+/(?:latest\.json|[0-9TZ.]+Z/(?:[a-z_]+/)?[a-z_]+\.jsonl?)", re.ASCII)
TYPES = {ext: kind for kind, ext in storage.EXTENSIONS.items()} | {
    "json": "application/json", "jsonl": "application/x-ndjson"}
FOREVER = "public, max-age=31536000, immutable"


def send_file(key: str, cache: str) -> Response:
    in_a_set = SET_FILE.fullmatch(key)
    if not in_a_set and not PUBLIC_FILE.fullmatch(key):
        raise missing("file")
    try:
        if in_a_set:  # these can be large, so they are passed on in parts
            data = storage.client().get_object(Bucket=settings.s3_bucket, Key=key)["Body"].iter_chunks(65536)
        else:
            data = iter([storage.get(key)])
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") in ("NoSuchKey", "404"):
            raise missing("file") from None
        raise Problem(503, "storage_unavailable", "The file cannot be loaded now. Try again soon.") from e
    return StreamingResponse(data, media_type=TYPES[key.rpartition(".")[2]],
                             headers={"Cache-Control": cache, "X-Content-Type-Options": "nosniff"})


@router.get("/files/{key:path}", response_class=Response, dependencies=[counted("image")])
def file(key: str) -> Response:
    return send_file(key, "public, max-age=60" if key.endswith("/latest.json") else FOREVER)


@router.get("/forms/{form_id}/image", response_class=Response, dependencies=[counted("image")])
def form_image(form_id: str) -> Response:
    """The file exactly as published. It changes when IEBC replaces the form."""
    with snapshot() as c:
        key = find_form(c, form_id)["storage_key"]
    return send_file(key, "public, max-age=60")


router.include_router(reads)
