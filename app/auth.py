"""OAuth client credentials for service accounts. Only hashes of secrets and tokens are stored."""
import base64
import binascii
import hashlib
import hmac
import secrets
from collections.abc import Callable
from typing import Annotated
from urllib.parse import unquote_plus

from fastapi import APIRouter, Depends, Form, Header, Request, Response

from app.db import tx
from app.errors import Problem
from app.limits import keyed, limit

TOKEN_SECONDS = 15 * 60
router = APIRouter()


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def cookie_sha(cookie: str) -> str:
    """How a helper's or reporter's cookie is stored. Keyed, and useless for matching any other kind of hash."""
    return keyed(f"cookie:{cookie}")


def _scrypt(secret: str, salt: bytes) -> str:
    return hashlib.scrypt(secret.encode(), salt=salt, n=2**14, r=8, p=1).hex()


def hash_secret(secret: str) -> str:
    salt = secrets.token_bytes(16)
    return f"{salt.hex()}${_scrypt(secret, salt)}"


def secret_matches(secret: str, stored: str) -> bool:
    salt, _, digest = stored.partition("$")
    return hmac.compare_digest(_scrypt(secret, bytes.fromhex(salt)), digest)


NOBODY = hash_secret(secrets.token_hex())  # compared when the client id is unknown, so timing does not reveal that


def _basic(header: str) -> tuple[str, str]:
    try:
        user, _, password = base64.b64decode(header[6:], validate=True).decode().partition(":")
    except (binascii.Error, UnicodeDecodeError):
        return "", ""
    return unquote_plus(user), unquote_plus(password)


def count_try(request: Request) -> None:
    limit("token", request, None)


@router.post("/oauth/token", dependencies=[Depends(count_try)])
def token(
    response: Response,
    grant_type: Annotated[str, Form()],
    client_id: Annotated[str, Form()] = "",
    client_secret: Annotated[str, Form()] = "",
    scope: Annotated[str, Form()] = "",
    authorization: Annotated[str, Header()] = "",
) -> dict[str, str | int]:
    if grant_type != "client_credentials":
        raise Problem(400, "unsupported_grant_type", "Use client_credentials.", error="unsupported_grant_type")
    if authorization.lower().startswith("basic "):
        client_id, client_secret = _basic(authorization)
    value = secrets.token_urlsafe(32)
    with tx() as c:  # the account stays locked, so a replaced secret cannot still give out a token
        account = c.execute(
            "SELECT secret_hash, scopes FROM service_accounts WHERE client_id = %s AND active FOR SHARE",
            (client_id.replace("\0", ""),),
        ).fetchone()
        if not secret_matches(client_secret, account["secret_hash"] if account else NOBODY) or not account:
            raise Problem(401, "invalid_client", "The client id or secret is wrong, or the account is switched off.",
                          {"WWW-Authenticate": "Basic"}, error="invalid_client")
        scopes = scope.split() or account["scopes"]
        if not set(scopes) <= set(account["scopes"]):
            raise Problem(400, "invalid_scope", "This account does not have that scope.", error="invalid_scope")
        c.execute("DELETE FROM service_tokens WHERE expires_at < now()")
        c.execute(
            """INSERT INTO service_tokens (token_sha, client_id, scopes, expires_at)
               VALUES (%s, %s, %s, now() + make_interval(secs => %s))""",
            (sha(value), client_id, scopes, TOKEN_SECONDS),
        )
    response.headers["Cache-Control"] = "no-store"
    return {"access_token": value, "token_type": "Bearer", "expires_in": TOKEN_SECONDS, "scope": " ".join(scopes)}


def require_scope(scope: str) -> Callable[[str], str]:
    """A dependency that checks the bearer token and gives back the client id."""

    def check(authorization: Annotated[str, Header()] = "") -> str:
        return client_of(authorization, scope)

    return check


def client_of(authorization: str, scope: str) -> str:
    kind, _, value = authorization.partition(" ")
    with tx() as c:
        row = c.execute(
            """SELECT a.client_id, %s = ANY(t.scopes) AND %s = ANY(a.scopes) AS allowed
               FROM service_tokens t JOIN service_accounts a USING (client_id)
               WHERE t.token_sha = %s AND t.expires_at > now() AND a.active""",
            (scope, scope, sha(value.strip())),
        ).fetchone()
    if kind.lower() != "bearer" or not row:
        raise Problem(401, "invalid_token", "A valid access token is needed.", {"WWW-Authenticate": "Bearer"})
    if not row["allowed"]:
        raise Problem(403, "missing_scope", f"This needs the {scope} scope.")
    return str(row["client_id"])
