"""`Idempotency-Key`: a change sent again after a lost reply runs once, and gets the first reply again.

Works for every changing route at once, from app/main.py. Only replies that worked are kept, for 24 hours: a change that
was refused changed nothing, so it may simply run again. Caller and key are stored together as one keyed hash, so
these rows never show that two requests came from the same phone."""
import asyncio
import json
import logging

import psycopg
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.db import Row, tx
from app.errors import Problem
from app.limits import keyed

log = logging.getLogger("ourtally")
KEEP = "24 hours"
GIVEN_UP = "10 minutes"  # a first request that has not finished by then died with its server
WAIT = 10.0              # seconds a second request waits for the first
COOKIES = ("staff", "helper", "reporter")
SECRETS = {"client_secret", "access_token"}  # fields that are shown once and never stored
# These start or prove who someone is, so their reply holds a new secret and cannot be given twice: they run again. A
# file is known by its own hash, so sending it again is safe, and it is too large to hold here.
RUN_AGAIN = {"/helpers", "/oauth/token", "/staff/passkey", "/staff/passkey/options", "/staff/session/options", "/forms"}


def runs_again(scope: Scope) -> bool:
    return scope["path"] in RUN_AGAIN or (scope["method"], scope["path"]) == ("POST", "/staff/session")


def caller(scope: Scope, headers: Headers) -> str:
    """Who is asking, as far as we know: a token, a cookie, or else the network and browser."""
    cookies = dict(part.strip().partition("=")[::2] for part in headers.get("cookie", "").split(";"))
    known = [headers.get("authorization", ""), *(cookies.get(name, "") for name in COOKIES)]
    if not any(known):
        known = [str((scope.get("client") or [""])[0]), headers.get("user-agent", "")]
    return json.dumps(known)


def begin(who: str, route: str, body_sha: str) -> Row | None:
    """Take the key. None: it is ours, so run the request. Otherwise the row of the first request, empty if it just went."""
    with tx() as c:
        c.execute("DELETE FROM idempotency WHERE at < now() - %s::interval OR (status IS NULL AND at < now() - %s::interval)",
                  (KEEP, GIVEN_UP))
        if c.execute("INSERT INTO idempotency (who, route, body_sha) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING RETURNING who",
                     (who, route, body_sha)).fetchone():
            return None
        return c.execute("SELECT route, body_sha, status, media_type, reply FROM idempotency WHERE who = %s", (who,)).fetchone() or {}


def finish(who: str, status: int, media_type: str, reply: bytes) -> None:
    with tx() as c:
        if not 200 <= status < 300:
            c.execute("DELETE FROM idempotency WHERE who = %s", (who,))
            return
        data = json.loads(reply) if "json" in media_type and reply else None
        if isinstance(data, dict) and SECRETS & set(data):
            status, reply = 409, b""
        c.execute("UPDATE idempotency SET status = %s, media_type = %s, reply = %s WHERE who = %s", (status, media_type, reply, who))


async def read_body(receive: Receive) -> bytes | None:
    parts = []
    while True:
        message = await receive()
        if message["type"] != "http.request":
            return None  # they hung up
        parts.append(message.get("body", b""))
        if not message.get("more_body"):
            return b"".join(parts)


async def once(app: ASGIApp, scope: Scope, receive: Receive, send: Send) -> None:
    """Run a changing request, unless the same one ran before."""
    headers = Headers(scope=scope)
    key = headers.get("idempotency-key")
    if key is None or runs_again(scope):
        return await app(scope, receive, send)
    if not 1 <= len(key) <= 200:
        raise Problem(400, "bad_key", "Idempotency-Key must have 1 to 200 characters.")
    body = await read_body(receive)
    if body is None:
        return
    who = keyed(f"idempotency:{caller(scope, headers)}:{key}")
    route = f"{scope['method']} {scope['path']}?{scope['query_string'].decode('latin-1')}"
    body_sha = keyed("body:" + body.hex())
    waited = 0.0
    while (first := await run_in_threadpool(begin, who, route, body_sha)) is not None:
        if first and (first["route"], first["body_sha"]) != (route, body_sha):
            raise Problem(422, "key_reused", "This Idempotency-Key was used for another request. Use a new key.")
        if first and first["status"] is not None:
            return await again(first, send)
        if waited >= WAIT:
            raise Problem(409, "still_running", "The first request with this key is still running.", {"Retry-After": "5"})
        await asyncio.sleep(0.2)
        waited += 0.2
    await run(app, scope, receive, send, who, body)


async def again(first: Row, send: Send) -> None:
    if first["status"] == 409:
        raise Problem(409, "already_done", "This was already done. The secret was shown once and is not stored. "
                                           "If you do not have it, make a new one.")
    headers = [(b"content-length", str(len(first["reply"])).encode())] if first["status"] != 204 else []
    if first["media_type"]:
        headers.append((b"content-type", first["media_type"].encode()))
    await send({"type": "http.response.start", "status": first["status"], "headers": headers})
    await send({"type": "http.response.body", "body": first["reply"]})


async def run(app: ASGIApp, scope: Scope, receive: Receive, send: Send, who: str, body: bytes) -> None:
    """Keep the reply before sending it, so that it is there however the sending goes."""
    unread, parts, kept = [body], list[bytes](), False
    start: Message = {}

    async def replay() -> Message:
        return {"type": "http.request", "body": unread.pop(), "more_body": False} if unread else await receive()

    async def keep(message: Message) -> None:
        nonlocal start, kept
        if message["type"] == "http.response.start":
            start = message
            return
        parts.append(message.get("body", b""))
        if message.get("more_body"):
            return
        reply, kept = b"".join(parts), True
        try:
            await run_in_threadpool(finish, who, start["status"], Headers(raw=start["headers"]).get("content-type", ""), reply)
        except psycopg.Error as e:  # the change itself is saved, so they must still hear about it
            log.error("a reply could not be kept: %s", type(e).__name__)
        await send(start)
        await send({"type": "http.response.body", "body": reply})

    try:
        await app(scope, replay, keep)
    finally:
        if not kept:
            await run_in_threadpool(finish, who, 500, "", b"")
