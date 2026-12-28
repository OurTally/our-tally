"""Limits on public actions. Counted per phone and per network, because a cookie is easy to throw away and
many phones share one network address. Neither the address nor the cookie is stored, only keyed hashes."""
import hashlib
import hmac
import ipaddress
import time

from fastapi import HTTPException, Request

from app.config import settings
from app.db import tx

MINUTE, HOUR, DAY = 60, 3600, 86400
# action: (per phone, per network, seconds)
LIMITS: dict[str, tuple[int, int, int]] = {
    "start_helping": (3, 60, HOUR),
    "task": (60, 3000, 10 * MINUTE),
    "answer": (60, 3000, 10 * MINUTE),
    "skip": (15, 600, HOUR),
    "flag": (10, 300, HOUR),
    "report": (10, 100, HOUR),
    "report_day": (30, 500, DAY),
    "notifications": (10, 300, HOUR),
    "sign_in": (5, 20, 15 * MINUTE),
    "token": (20, 20, MINUTE),
    "read": (300, 6000, MINUTE),
}


def keyed(text: str) -> str:
    """A hash that cannot be reversed by trying every address, because it needs our secret key."""
    return hmac.new(settings.secret_key.encode(), text.encode(), hashlib.sha256).hexdigest()


def network(request: Request, wide: bool = False) -> str:
    """A keyed hash of the caller's network: one IPv4 address or IPv6 /64, or with `wide` its /24 or /48."""
    host = request.client.host if request.client else "0.0.0.0"
    try:
        ip = ipaddress.ip_address(host)
        if isinstance(ip, ipaddress.IPv6Address):
            ip = ip.ipv4_mapped or ipaddress.ip_network(f"{ip}/{48 if wide else 64}", strict=False).network_address
        if wide and isinstance(ip, ipaddress.IPv4Address):
            ip = ipaddress.ip_network(f"{ip}/24", strict=False).network_address
        host = str(ip)
    except ValueError:
        pass
    return keyed(("wide:" if wide else "") + host)


def limit(action: str, request: Request, phone: str | None) -> None:
    """Count one try and refuse it with 429 when over. `phone` is the hash of the cookie, if there is one.
    Uses its own transaction so tries that fail later still count."""
    per_phone, per_network, seconds = LIMITS[action]
    now = int(time.time())
    window = now - now % seconds
    who = [(f"net:{network(request)}", per_network)] + ([(f"phone:{phone}", per_phone)] if phone else [])
    over = False
    with tx() as c:
        for key, allowed in sorted(who):
            row = c.execute(
                """INSERT INTO rate_limits (action, who, until) VALUES (%s, %s, to_timestamp(%s))
                   ON CONFLICT (action, who, until) DO UPDATE SET tries = rate_limits.tries + 1 RETURNING tries""",
                (action, key, window + seconds),
            ).fetchone()
            over |= row is not None and row["tries"] > allowed
        if now % 50 == 0:
            c.execute("DELETE FROM rate_limits WHERE until < now()")
    if over:
        raise HTTPException(
            429, {"code": "too_many_tries", "message": "Too many tries. Please wait and try again."},
            {"Retry-After": str(window + seconds - now)},
        )
