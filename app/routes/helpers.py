"""Helping without an account: a random cookie ties a phone to its answers, and only the cookie's hash is stored."""
import random
import secrets
from typing import Annotated, Any, Literal

import cv2
import httpx
from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app import flags, handout, leaderboard, practice, storage, tasks
from app.auth import cookie_sha, sha
from app.config import settings
from app.db import Conn, Row, tx
from app.limits import limit, network
from app.own_work import STAFF_COOKIE, remember_before_forgetting
from app.sessions import touch
from app.tasks import fail
from app.workers import images

router = APIRouter()
COOKIE = "helper"
PRIVATE = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
PROBLEMS = {
    "claim_expired": "Time ran out for this one. Please take another.",
    "form_replaced": "This form was replaced or is being read again. Please take another.",
    "already_answered": "You have already answered this one.",
}


def passes_bot_check(token: str) -> bool:
    """Ask Cloudflare Turnstile. Without a secret it always passes; app/config.py allows that only locally."""
    if not settings.turnstile_secret:
        return True
    if not token:
        fail(403, "bot_check_missing", "Please complete the bot check first.")
    try:
        reply = httpx.post(
            "https://challenges.cloudflare.com/turnstile/v0/siteverify",
            data={"secret": settings.turnstile_secret, "response": token}, timeout=5,
        )
        return reply.json().get("success") is True
    except (httpx.HTTPError, ValueError):
        fail(503, "bot_check_down", "New helpers cannot start right now. Please try again soon.")


def phone(request: Request) -> str | None:
    """The hash of this phone's cookie, if it has one."""
    cookie = request.cookies.get(COOKIE)
    return cookie_sha(cookie) if cookie else None


def cookies(request: Request) -> list[str]:
    """The hashes this browser may have worked or sent reports with."""
    return [cookie_sha(value) for name in (COOKIE, "reporter") if (value := request.cookies.get(name))]


def find_helper(request: Request) -> str | None:
    with tx() as c:
        row = c.execute("SELECT id, reset_due FROM helpers WHERE cookie_sha = %s", (phone(request),)).fetchone()
        if row and row["reset_due"]:
            leaderboard.start_again(c, row["id"])
    return row["id"] if row else None


def helper_doing(action: str) -> Any:
    """The helper making this request, after counting it against the limits."""
    def check(request: Request) -> str:
        limit(action, request, phone(request))
        helper = find_helper(request)
        if not helper:
            fail(401, "not_started", "Start helping first.")
        return helper
    return Depends(check)


class Start(BaseModel):
    bot_check: str = Field(default="", max_length=4000)


@router.get("/helpers/bot-check")
def bot_check(request: Request) -> Row:
    """What the browser needs to run the bot check before POST /helpers. `site_key` is null when there is none."""
    limit("read", request, phone(request))
    return {"site_key": settings.turnstile_site_key or None}


def start_limit(request: Request) -> None:
    limit("start_helping", request, phone(request))


@router.post("/helpers", status_code=201, dependencies=[Depends(start_limit)])
def start(body: Start, request: Request, response: Response) -> Row:
    """Start helping. Nothing to fill in. A phone that already started keeps its place."""
    helper = find_helper(request)
    if not helper:
        if not passes_bot_check(body.bot_check):
            fail(403, "bot_check_failed", "The bot check did not pass. Please try again.")
        cookie = secrets.token_urlsafe(32)
        with tx() as c:
            c.execute("INSERT INTO helpers (cookie_sha, network_sha) VALUES (%s, %s)", (cookie_sha(cookie), network(request)))
        response.set_cookie(COOKIE, cookie, max_age=365 * 86400, httponly=True, secure=True, samesite="strict")
    with tx() as c:
        return {"started": True, **leaderboard.notice(c, helper)}


@router.delete("/helpers/me", status_code=204)
def forget(helper: Annotated[str, helper_doing("notifications")], request: Request, response: Response) -> None:
    """Forget this phone, its visits and its name on the leaderboard. Its answers stay. Those on tasks still open stop
    counting, because without the visit we could no longer tell whether the same person answers again."""
    with tx() as c:
        tasks.lock_helper(c, helper)
        remember_before_forgetting(c, sha(request.cookies.get(STAFF_COOKIE, "")), cookies(request))
        tasks.discount(c, helper)
        leaderboard.forget(c, helper)
        c.execute("UPDATE claims SET state = 'expired' WHERE helper_id = %s AND state = 'active'", (helper,))
        c.execute("UPDATE claims SET session_id = NULL, network_sha = NULL WHERE helper_id = %s", (helper,))
        c.execute("DELETE FROM helper_sessions WHERE helper_id = %s", (helper,))
        c.execute(
            """UPDATE helpers SET cookie_sha = %s, network_sha = NULL, push = NULL, quiet = NULL, trusted = false
               WHERE id = %s""",
            (cookie_sha(secrets.token_urlsafe(32)), helper),
        )
    response.delete_cookie(COOKIE, httponly=True, secure=True, samesite="strict")


@router.post("/tasks/next", responses={204: {"description": "No task is available right now. With the header "
                                                        "`Nothing-Left: answered-nearby`, others on this network answered what is open"}})
def next_task(helper: Annotated[str, helper_doing("task")], request: Request, response: Response,
              leave: Annotated[str, Body(embed=True, max_length=60)] = "") -> Any:
    """One random task; nobody can choose one. `leave`: the claim a page opened again no longer shows, until the limit."""
    with tx() as c:
        given_back = bool(leave) and handout.is_showing(c, helper, leave)
    try:
        if given_back:
            limit("release", request, phone(request))
    except HTTPException:
        given_back = False
    with tx() as c:
        visit = touch(c, request, helper)
        task = handout.next_task(c, helper, visit, cookies(request), leave if given_back else None)
        nearby = not task and handout.answered_nearby(c, helper, visit)
        if task:
            task |= leaderboard.notice(c, helper)
    if not task:
        return Response(status_code=204, headers={"Nothing-Left": "answered-nearby"} if nearby else {})
    response.headers["Cache-Control"] = "no-store"
    return task


@router.post("/claims/{claim_id}/answer")
def answer(claim_id: str, body: tasks.Answer, helper: Annotated[str, helper_doing("answer")], request: Request) -> Row:
    """The reply never says whether the answer matched anything."""
    with tx() as c:
        session = touch(c, request, helper)
        problem = tasks.take_answer(c, tasks.lock_helper(c, helper), claim_id, body, session, network(request), cookies(request))
    if problem:
        fail(409, problem, PROBLEMS[problem])
    practice.count_earlier(helper, cookies(request))
    return {"received": True}


@router.post("/claims/{claim_id}/skip")
def skip(claim_id: str, helper: Annotated[str, helper_doing("skip")], request: Request) -> Row:
    with tx() as c:
        touch(c, request, helper)
        tasks.skip(c, helper, claim_id)
    return {"received": True}


class Flag(BaseModel):
    problem: flags.Wrong


@router.post("/claims/{claim_id}/flag")
def flag(claim_id: str, body: Flag, helper: Annotated[str, helper_doing("flag")], request: Request) -> Row:
    """Mark a task as wrong instead of guessing."""
    with tx() as c:
        session = touch(c, request, helper)
        flags.flag(c, tasks.lock_helper(c, helper), claim_id, body.problem, session, network(request), cookies(request))
    return {"received": True}


# Pictures ---------------------------------------------------------------------------------------------------

def picture(row: Row, field: str | None, cut: Literal["asks", "boxes"] = "asks") -> Response:
    """The close-up of one field (`asks`), its whole row (`boxes`), or the whole form when `field` is None: exactly as
    published, except that a PDF is shown as the picture we made of its page, because phones cannot show a PDF inside a
    web page."""
    prep = row["prep"]
    if field is not None:
        key = (prep.get(cut) or {}).get(field)
    else:
        key = prep.get("page") if row["media_type"] == "application/pdf" and prep.get("page") else row["storage_key"]
    if not key:
        fail(404, "no_close_up", "There is no close-up. Please use the whole form.")
    kind = {"png": "image/png", "pdf": "application/pdf"}.get(key.rpartition(".")[2], "image/jpeg")
    return Response(storage.get(key), media_type=kind, headers=PRIVATE)


def fresh_copy(original: Response) -> Response:
    """The same picture in new bytes. Known items are not secret: their files and numbers are public. This only stops a
    script from finding the file by its hash."""
    try:
        if original.media_type == "application/pdf":
            image, _ = images.open_page(bytes(original.body), original.media_type)
        else:
            image = images.decode(bytes(original.body))
    except images.BadImage:
        fail(404, "no_picture", "This picture cannot be shown. Please skip this one.")
    edge = random.randint(1, 12)
    image = cv2.copyMakeBorder(image, edge, edge, edge, edge, cv2.BORDER_REPLICATE)
    return Response(images.jpeg(image, quality=random.randint(85, 92)), media_type="image/jpeg", headers=PRIVATE)


def claimed(c: Conn, claim_id: str, token: str) -> Row:
    row = c.execute(
        """SELECT v.storage_key, v.media_type, v.prep, t.field
           FROM claims c JOIN tasks t ON t.id = c.task_id JOIN form_versions v ON v.id = t.version_id
           WHERE c.id = %s AND c.image_token = %s AND c.state = 'active' AND c.expires_at > now()""",
        (claim_id, token),
    ).fetchone()
    if not row:
        fail(404, "not_found", "This picture is no longer available.")
    return row


@router.get("/claims/{claim_id}/image", response_class=Response)
def close_up(claim_id: str, token: str, request: Request) -> Response:
    limit("image", request, phone(request))
    with tx() as c:
        row = claimed(c, claim_id, token)
    return fresh_copy(picture(row, row["field"]))


@router.get("/claims/{claim_id}/row", response_class=Response)
def whole_row(claim_id: str, token: str, request: Request) -> Response:
    """The asked row at full width, from its printed label to the end of the number box."""
    limit("image", request, phone(request))
    with tx() as c:
        row = claimed(c, claim_id, token)
    return fresh_copy(picture(row, row["field"], "boxes"))


@router.get("/claims/{claim_id}/form", response_class=Response)
def whole_form(claim_id: str, token: str, request: Request) -> Response:
    limit("image", request, phone(request))
    with tx() as c:
        row = claimed(c, claim_id, token)
    return fresh_copy(picture(row, None))
