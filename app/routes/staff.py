"""Reviewers and admins: invites, passkey sign-in, and their own sessions."""
import json
import secrets
from typing import Any

import webauthn
from fastapi import APIRouter, Request, Response
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url, options_to_json
from webauthn.helpers.structs import AuthenticatorSelectionCriteria, ResidentKeyRequirement, UserVerificationRequirement

from app import health
from app.auth import sha
from app.db import Conn, Row, audit, tx
from app.limits import forgive, limit
from app.passkeys import BAD_PASSKEY, SIGN_IN, challenge_of, new_challenge, refuse, site
from app.routes import reviews
from app.staff_sessions import COOKIE, Staff, end_sessions, open_session
from app.tasks import fail

__all__ = ["Staff", "invite", "router"]
router = APIRouter()
router.include_router(reviews.router)


class Invited(BaseModel):
    invite: str = Field(max_length=200)


class Passkey(BaseModel):
    credential: dict[str, Any]


class NewPasskey(Invited, Passkey):
    pass


def invited(c: Conn, invite: str) -> Row:
    row = c.execute(
        "SELECT id, handle, role FROM staff WHERE invite_sha = %s AND invite_expires > now() AND NOT suspended FOR UPDATE",
        (sha(invite),),
    ).fetchone()
    return row or refuse()


@router.post("/staff/passkey/options")
def passkey_options(body: Invited, request: Request) -> Any:
    """First step of accepting an invite: what the browser needs to make a passkey."""
    limit("sign_in", request, sha(body.invite))
    with tx() as c:
        person = invited(c, body.invite)
    options = webauthn.generate_registration_options(
        rp_id=site()[0], rp_name="OurTally", user_name=person["handle"], user_id=person["id"].encode(),
        challenge=new_challenge(body.invite),
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED, user_verification=UserVerificationRequirement.REQUIRED),
    )
    return json.loads(options_to_json(options))


@router.post("/staff/passkey", status_code=201)
def save_passkey(body: NewPasskey, request: Request, response: Response) -> Row:
    """Finish accepting an invite. The new passkey replaces any older one, and the invite stops working."""
    limit("sign_in", request, sha(body.invite))
    challenge = challenge_of(body.credential, body.invite)
    with tx() as c:
        person = invited(c, body.invite)
        try:
            made = webauthn.verify_registration_response(
                credential=body.credential, expected_challenge=challenge, expected_rp_id=site()[0],
                expected_origin=site()[1], require_user_verification=True,
            )
        except BAD_PASSKEY:
            refuse()
        key = {"id": bytes_to_base64url(made.credential_id), "public_key": bytes_to_base64url(made.credential_public_key),
               "sign_count": made.sign_count}
        c.execute("UPDATE staff SET passkeys = %s, invite_sha = NULL, invite_expires = NULL WHERE id = %s",
                  (Jsonb([key]), person["id"]))
        c.execute("UPDATE staff_sessions SET ended_at = now() WHERE staff_id = %s AND ended_at IS NULL", (person["id"],))
        audit(c, "staff", "staff_passkey_saved", {"role": person["role"]})
        return open_session(c, person["id"], request, response)


@router.post("/staff/session/options")
def session_options(request: Request) -> Any:
    """The passkey itself says who is signing in, so this never reveals which people exist."""
    limit("read", request, None)
    options = webauthn.generate_authentication_options(
        rp_id=site()[0], challenge=new_challenge(SIGN_IN), user_verification=UserVerificationRequirement.REQUIRED)
    return json.loads(options_to_json(options))


@router.post("/staff/session", status_code=201)
def sign_in(body: Passkey, request: Request, response: Response) -> Row:
    passkey = str(body.credential.get("id"))
    limit("sign_in", request, sha(passkey))
    challenge = challenge_of(body.credential, SIGN_IN)
    with tx() as c:
        person = c.execute(
            "SELECT id, passkeys FROM staff WHERE passkeys @> %s AND NOT suspended FOR UPDATE", (Jsonb([{"id": passkey}]),)
        ).fetchone() or refuse()
        key = person["passkeys"][0]
        try:
            seen = webauthn.verify_authentication_response(
                credential=body.credential, expected_challenge=challenge, expected_rp_id=site()[0],
                expected_origin=site()[1], credential_public_key=base64url_to_bytes(key["public_key"]),
                credential_current_sign_count=key["sign_count"], require_user_verification=True,
            )
        except BAD_PASSKEY:
            refuse()
        c.execute("UPDATE staff SET passkeys = %s WHERE id = %s",
                  (Jsonb([{**key, "sign_count": seen.new_sign_count}]), person["id"]))
        role = open_session(c, person["id"], request, response)
    forgive("sign_in", request, sha(passkey))
    return role


@router.delete("/staff/session", status_code=204)
def sign_out(staff: Staff, response: Response) -> None:
    with tx() as c:
        end_sessions(c, staff["id"], staff["session"])
        audit(c, "staff", "staff_signed_out", {"sessions": 1})
    response.delete_cookie(COOKIE, httponly=True, secure=True, samesite="strict")


@router.get("/staff/sessions")
def my_sessions(staff: Staff) -> Row:
    with tx() as c:
        rows = c.execute(
            """SELECT id, device, started_at, last_seen_at, expires_at, id = %s AS this_one FROM staff_sessions
               WHERE staff_id = %s AND ended_at IS NULL AND expires_at > now() ORDER BY last_seen_at DESC""",
            (staff["session"], staff["id"]),
        ).fetchall()
    return {"sessions": rows}


@router.delete("/staff/sessions", status_code=204)
def end_all_my_sessions(staff: Staff) -> None:
    """Sign out everywhere, including here."""
    with tx() as c:
        audit(c, "staff", "staff_signed_out", {"sessions": end_sessions(c, staff["id"])})


@router.delete("/staff/sessions/{session_id}", status_code=204)
def end_my_session(session_id: str, staff: Staff) -> None:
    with tx() as c:
        if not end_sessions(c, staff["id"], session_id):
            fail(404, "not_found", "This is not one of your open sessions.")
        audit(c, "staff", "staff_signed_out", {"sessions": 1})


@router.get("/staff/health")
def staff_health(staff: Staff) -> Row:
    return health.status()


def invite(handle: str, role: str) -> str:
    """Make a one-time invite for a new person, or for someone who lost their passkey. Returns the token; only its hash
    is stored. The old passkey works until the invite is accepted. A role is changed by an admin, never by an invite."""
    token = secrets.token_urlsafe(32)
    with tx() as c:
        saved = c.execute(
            """INSERT INTO staff (handle, role, invite_sha, invite_expires) VALUES (%s, %s, %s, now() + interval '24 hours')
               ON CONFLICT (handle) DO UPDATE SET invite_sha = excluded.invite_sha, invite_expires = excluded.invite_expires
               WHERE staff.role = excluded.role""",
            (handle, role, sha(token)),
        ).rowcount
        if not saved:
            raise ValueError(f"{handle} already has another role. An admin can change it.")
        audit(c, "server", "staff_invited", {"role": role})
    return token
