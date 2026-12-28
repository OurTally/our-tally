"""Passkey challenges. Each is signed for one purpose, signing in or one invite, and works once, for five minutes."""
import hmac
import secrets
import time
from typing import NoReturn
from urllib.parse import urlsplit

from webauthn.helpers import base64url_to_bytes, parse_client_data_json
from webauthn.helpers.exceptions import WebAuthnException

from app.config import settings
from app.db import Row, tx
from app.tasks import fail

CHALLENGE_SECONDS = 300
SIGN_IN = "sign in"
BAD_PASSKEY = (WebAuthnException, ValueError, KeyError, TypeError, AttributeError)


def _signed(body: bytes, purpose: str) -> bytes:
    return hmac.digest(settings.secret_key.encode(), b"passkey:" + body + purpose.encode(), "sha256")


def new_challenge(purpose: str) -> bytes:
    body = secrets.token_bytes(24) + int(time.time()).to_bytes(8)
    return body + _signed(body, purpose)


def use_challenge(credential: Row, purpose: str) -> bytes:
    """The challenge inside a browser's reply, if we made it for this purpose and nobody has used it."""
    challenge = parse_client_data_json(base64url_to_bytes(credential["response"]["clientDataJSON"])).challenge
    body = challenge[:32]
    if not hmac.compare_digest(challenge[32:], _signed(body, purpose)):
        raise ValueError("not our challenge")
    made = int.from_bytes(body[24:])
    if made < time.time() - CHALLENGE_SECONDS:
        raise ValueError("old challenge")
    with tx() as c:  # its own transaction, so a challenge is used up even when the sign-in fails. Kept longer than it works
        new = c.execute("""INSERT INTO rate_limits (action, who, until) VALUES ('used challenge', %s, to_timestamp(%s))
                           ON CONFLICT DO NOTHING""", (body.hex(), made + 2 * CHALLENGE_SECONDS)).rowcount
    if not new:
        raise ValueError("used challenge")
    return challenge


def challenge_of(credential: Row, purpose: str) -> bytes:
    try:
        return use_challenge(credential, purpose)
    except BAD_PASSKEY:
        refuse()


def refuse() -> NoReturn:
    fail(401, "sign_in_failed", "Sign-in did not work. Please try again.")


def site() -> tuple[str, str]:
    """The host name passkeys belong to, and the exact origin."""
    url = urlsplit(settings.site_url)
    return url.hostname or "", f"{url.scheme}://{url.netloc}"
