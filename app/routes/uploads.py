"""Form uploads from our scraper. app/linking.py decides which form each file belongs to."""
import re
from datetime import UTC, datetime, timedelta
from typing import Annotated
from urllib.parse import urlsplit

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Depends, Form, Query, Request, Response, UploadFile
from pydantic import AwareDatetime

from app import open_file, settle, storage, waiting
from app.auth import require_scope
from app.db import Conn, Row, audit, tx
from app.errors import Problem
from app.jobs import enqueue
from app.limits import keyed, limit, network
from app.linking import FILE_LOCK, STATION_SLOT, check_election, disregarded_to_reviewer, find_slot, link, seen_again
from app.routes.reads import Cursor, Limit
from app.shown import number, page

__all__ = ["STATION_SLOT", "link", "router"]
router = APIRouter()
Client = Annotated[str, Depends(require_scope("forms:write"))]
MAX_FILE = 15 * 1024 * 1024
SOURCE_HOST = "forms.iebc.or.ke"
MAGIC = {b"\xff\xd8\xff": "image/jpeg", b"\x89PNG\r\n\x1a\n": "image/png", b"%PDF-": "application/pdf"}


def media_type(data: bytes) -> str:
    for start, kind in MAGIC.items():
        if data.startswith(start):
            return kind
    raise Problem(415, "wrong_type", "Only JPEG, PNG and PDF files are accepted.")


def check_source(url: str) -> None:
    try:
        parts = urlsplit(url)
        ok = parts.scheme == "https" and parts.netloc.lower() == SOURCE_HOST
    except ValueError:
        ok = False
    if not ok or len(url) > 1000 or not re.fullmatch(r"[!-\[\]-~]+", url):  # plain ASCII, no spaces or backslash
        raise Problem(422, "wrong_source", f"source_url must be an https address on {SOURCE_HOST}.")


def _new_version(
    c: Conn, data: bytes, kind: str, url: str, fetched_at: datetime, election_id: str | None, opens: bool
) -> str:
    digest, key = storage.name_of(data, kind)
    row = c.execute(
        """INSERT INTO form_versions (sha256, storage_key, media_type, bytes, source_url, fetched_at, flags,
             failed_reason) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
        (digest, key, kind, len(data), url, fetched_at, [] if opens else ["cannot_be_opened"],
         None if opens else f"{settle.NOT_USABLE}The file cannot be opened.")).fetchone()
    assert row
    version_id = str(row["id"])
    slot = find_slot(c, election_id, url) if election_id else None
    form_id = link(c, version_id, election_id, slot, fetched_at, opens) if election_id and slot else None
    if opens and not (election_id and waiting.is_draft(c, election_id)):
        enqueue(c, "preprocess", version_id, 1)
    audit(c, "service account", "file_received",
          {"version_id": version_id, "form_id": form_id, "sha256": digest, "source_url": url,
           "election_id": election_id, "opens": opens})
    return version_id


def ingest(data: bytes, url: str, fetched_at: datetime, sent_by: str, election_id: str | None = None) -> Row:
    """Take in one file. All of it is saved, with its first job, or none of it."""
    kind, digest = media_type(data), storage.sha256(data)
    find = "SELECT id FROM form_versions WHERE sha256 = %s"
    with tx() as c:
        seen_before = c.execute(find, (digest,)).fetchone()
    try:
        opens = seen_before is not None or open_file.opens(data, kind)  # slow, so not inside the transaction
    except TimeoutError as e:
        raise Problem(503, "busy", "The file could not be checked in time. Try again later.", {"Retry-After": "60"}) from e
    if not seen_before:  # stored before anything is locked, because storage can hang; a file nobody records does no harm
        try:
            storage.put_original(data, kind)
        except (BotoCoreError, ClientError) as e:
            raise Problem(503, "storage_unavailable", "The file could not be stored. Try again later.",
                          {"Retry-After": "60"}) from e
    with tx() as c:
        on = c.execute("SELECT value FROM settings WHERE key = 'uploads_on'").fetchone()
        if not on or on["value"] is not True:
            raise Problem(503, "uploads_paused", "Uploads are paused.", {"Retry-After": "300"})
        # Opening the file took a while. An account switched off meanwhile must not save it; the lock makes the switch wait.
        if not c.execute("SELECT 1 FROM service_accounts WHERE client_id = %s AND active FOR SHARE", (sent_by,)).fetchone():
            raise Problem(401, "invalid_token", "This account is switched off.", {"WWW-Authenticate": "Bearer"})
        c.execute(FILE_LOCK, (digest,))
        if election_id and not check_election(c, election_id):
            raise Problem(409, "election_closed", "This election is closed.")
        if election_id and (slot := find_slot(c, election_id, url)) and not slot["ready"]:
            raise Problem(409, "seat_without_candidates",
                          "The candidates of this seat are not loaded yet. Send them first, then this form again.")
        known = c.execute(find, (digest,)).fetchone()
        if known:
            seen_again(c, known["id"], url, fetched_at, election_id)
        version_id = known["id"] if known else _new_version(c, data, kind, url, fetched_at, election_id, opens)
        seen = c.execute(
            """INSERT INTO sightings (version_id, source_url, fetched_at, sent_by) VALUES (%s, %s, %s, %s)
               RETURNING upload_id""", (version_id, url, fetched_at, sent_by)).fetchone()
        assert seen
    return {"upload_id": seen["upload_id"], "duplicate": known is not None, "status": "received"}


@router.post("/forms", status_code=202)
def post_form(
    request: Request,
    response: Response,
    client: Client,
    file: UploadFile,
    sha256: Annotated[str, Form(pattern="^[0-9a-fA-F]{64}$")],
    source_url: Annotated[str, Form()],
    fetched_at: Annotated[AwareDatetime, Form()],
    election_id: Annotated[str | None, Form(pattern="^[a-z0-9-]{3,60}$")] = None,
) -> Row:
    limit("upload", request, client)
    check_source(source_url)
    if fetched_at > datetime.now(UTC) + timedelta(minutes=5):  # it would block every later replacement
        raise Problem(422, "fetched_in_future", "fetched_at is in the future.")
    data = file.file.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise Problem(413, "too_large", "Files can be up to 15 MB.")
    if storage.sha256(data) != sha256.lower():
        raise Problem(422, "hash_mismatch", "The file does not match its sha256. Send it again.")
    saved = ingest(data, source_url, fetched_at, client, election_id)
    if saved["duplicate"]:
        response.status_code = 200
    return saved


MINE = """SELECT s.id, s.upload_id, s.source_url, v.sha256, s.fetched_at, s.seen_at, v.id AS version_id, v.form_id,
    v.votes_status AS status, coalesce(f.current_version_id = v.id, false) AS current,
    s.id > (SELECT min(id) FROM sightings WHERE version_id = v.id) AS duplicate,
    'iebc_disregarded' = ANY(v.flags) AS disregarded,
    CASE WHEN f.id IS NOT NULL THEN jsonb_build_object('county', up.county, 'constituency', up.constituency,
      'ward', up.ward, 'centre', st.centre_name, 'stream', st.stream) END AS place
  FROM sightings s JOIN form_versions v ON v.id = s.version_id LEFT JOIN forms f ON f.id = v.form_id
  LEFT JOIN stations st ON st.id = f.station_id CROSS JOIN LATERAL (
    WITH RECURSIVE above AS (SELECT * FROM areas WHERE id = coalesce(st.ward_id, f.area_id)
      UNION ALL SELECT a.* FROM areas a JOIN above ON a.id = above.parent_id)
    SELECT max(name) FILTER (WHERE kind = 'county') AS county, max(name) FILTER (WHERE kind = 'constituency') AS constituency,
      max(name) FILTER (WHERE kind = 'ward') AS ward FROM above) up
  WHERE s.sent_by = %(client)s AND s.id > %(after)s AND coalesce(f.election_id, (SELECT l.detail->>'election_id'
      FROM audit_log l WHERE l.action = 'file_received' AND l.detail->>'version_id' = v.id LIMIT 1)) = %(election)s
  ORDER BY s.id LIMIT %(n)s"""


@router.get("/uploads")
def my_uploads(client: Client, election: Annotated[str, Query(max_length=60)], after: Cursor = "0",
               limit: Limit = 1000) -> Row:
    """Everything this account sent for an election, repeats too, oldest first: a scraper that lost its notes starts here.
    A file without a form yet belongs to the election named when it first arrived."""
    with tx() as c:
        if not c.execute("SELECT 1 FROM elections WHERE id = %s", (election,)).fetchone():
            raise Problem(422, "unknown_election", "There is no such election.")
        rows = c.execute(MINE, {"client": client, "after": number(after), "election": election, "n": limit + 1}).fetchall()
    answer = page(rows, limit, "id")
    for r in rows:
        del r["id"]
    return answer


@router.get("/uploads/{upload_id}")
def get_upload(upload_id: str, client: Client) -> Row:
    with tx() as c:
        row = c.execute(
            """SELECT s.upload_id, s.seen_at, v.id AS version_id, v.sha256, v.form_id, v.votes_status AS status,
                 coalesce(f.current_version_id = v.id, false) AS current,
                 s.id > (SELECT min(id) FROM sightings WHERE version_id = v.id) AS duplicate
               FROM sightings s JOIN form_versions v ON v.id = s.version_id LEFT JOIN forms f ON f.id = v.form_id
               WHERE s.upload_id = %s AND s.sent_by = %s""", (upload_id, client)).fetchone()
    if not row:
        raise Problem(404, "unknown_upload", "There is no such upload.")
    return row


@router.post("/uploads/{upload_id}/disregarded")
def disregarded(upload_id: str, request: Request, client: Client) -> Row:
    """IEBC marks this form "Disregarded". A reviewer looks at it. Its votes stay counted until then, and a newer file
    can still replace it. Safe to send again."""
    limit("upload", request, client)
    with tx() as c:
        seen = c.execute("SELECT version_id FROM sightings WHERE upload_id = %s AND sent_by = %s",
                         (upload_id, client)).fetchone()
        if not seen:
            raise Problem(404, "unknown_upload", "There is no such upload.")
        version_id = seen["version_id"]
        waits = waiting.not_open(c, version_id)  # then a reviewer gets it when the seat opens
        version = settle.lock_version(c, version_id)
        new = c.execute("""UPDATE form_versions SET flags = array_append(flags, 'iebc_disregarded')
                           WHERE id = %s AND NOT 'iebc_disregarded' = ANY(flags) RETURNING id""", (version_id,)).fetchone()
        if new:
            audit(c, "service account", "iebc_disregarded", {"version_id": version_id})
        if new and version and version["form_id"] and not waits:
            disregarded_to_reviewer(c, version_id, keyed(f"service:{client}"), network(request))
        with_reviewer = c.execute("""SELECT 1 FROM tasks WHERE version_id = %s AND field = 'whole_form' AND state = 'reviewer'""",
                            (version_id,)).fetchone()
    return {"version_id": version_id, "with_reviewer": with_reviewer is not None}
