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
WITHOUT_BOT_CHECK = 60  # phones that may start from one network in an hour, while nothing stops a script
# action: (per phone, per network, seconds). In Kenya hundreds of honest phones can share one address of a mobile company,
# and a shared link brings many at once. An address still counts once for each number, whatever is allowed here.
LIMITS: dict[str, tuple[int, int, int]] = {
    "start_helping": (3, 2000, HOUR),
    "task": (300, 30_000, 10 * MINUTE),  # the next number comes by itself, and a quick person reads one in 3 seconds
    "answer": (300, 30_000, 10 * MINUTE),
    "release": (60, 30_000, 10 * MINUTE),  # opening Help again gives another number: no way to look for a chosen one
    "skip": (15, 600, HOUR),
    "flag": (10, 300, HOUR),
    "report": (10, 100, HOUR),
    "report_day": (30, 500, DAY),
    "notifications": (10, 300, HOUR),
    "name": (20, 300, HOUR),  # choosing a name for the leaderboard
    "name_report": (10, 100, HOUR),
    "shared": (10, 2000, HOUR),  # someone came by a shared link
    "sign_in": (5, 20, 15 * MINUTE),
    "token": (20, 20, MINUTE),
    "read": (300, 6000, MINUTE),
    "image": (120, 10_000, MINUTE),
    "export": (10, 60, HOUR),
    "upload": (10, 100, 1),  # each service account counts as one phone
}


def keyed(text: str) -> str:
    """A hash that cannot be reversed by trying every address, because it needs our secret key."""
    return hmac.new(settings.secret_key.encode(), text.encode(), hashlib.sha256).hexdigest()


def visitor(request: Request) -> str:
    """The address that the visitor comes from, as told by whoever stands in front of us. Anyone can write a header, so
    our own front has to send its secret with it."""
    said, ours = request.headers.get("ourtally-proxy", ""), settings.proxy_secret
    if ours and hmac.compare_digest(said.encode(), ours.encode()):
        return request.headers.get("ourtally-visitor", "")
    if settings.client_ip_header:
        return request.headers.get(settings.client_ip_header, "")
    return request.client.host if request.client else ""


def network(request: Request, wide: bool = False) -> str:
    """A keyed hash of the caller's network: one IPv4 address, or an IPv6 /48, because one home or company can hold
    65,536 smaller IPv6 networks. With `wide`, IPv4 is grouped by /24 too."""
    host = "unknown"  # anything that is not an address counts as one network, so made-up text gains nothing
    try:
        ip = ipaddress.ip_address(visitor(request))
        if isinstance(ip, ipaddress.IPv6Address):
            ip = ip.ipv4_mapped or ipaddress.ip_network(f"{ip}/48", strict=False).network_address
        if wide and isinstance(ip, ipaddress.IPv4Address):
            ip = ipaddress.ip_network(f"{ip}/24", strict=False).network_address
        host = str(ip)
    except ValueError:
        pass
    return keyed(("wide:" if wide else "") + host)


def slice_end(seconds: int, now: int) -> int:
    """When a try made now stops counting."""
    step = max(1, seconds // 10)
    return now - now % step + seconds + (step if step < seconds else 0)


def in_words(seconds: int) -> str:
    minutes = -(-seconds // MINUTE)
    if minutes <= 90:
        return "1 minute" if minutes == 1 else f"{minutes} minutes"
    return f"{-(-minutes // 60)} hours"


def forgive(action: str, request: Request, phone: str) -> None:
    """Take back one try that turned out well, where only failures should count."""
    now = int(time.time())
    with tx() as c:
        for who in sorted((f"net:{network(request)}", f"phone:{phone}")):
            c.execute("""UPDATE rate_limits SET tries = tries - 1 WHERE (action, who, until) = (SELECT action, who, until FROM rate_limits
                         WHERE action = %s AND who = %s AND until BETWEEN to_timestamp(%s) AND to_timestamp(%s) AND tries > 0
                         ORDER BY until DESC LIMIT 1)""", (action, who, now, slice_end(LIMITS[action][2], now)))


def limit(action: str, request: Request, phone: str | None) -> None:
    """Count one try and refuse it with 429 when over. `phone` is the hash of the cookie, if there is one.
    Uses its own transaction so tries that fail later still count. A refused try does not count.
    A window is counted in ten slices, so a limit also holds across the edge between two windows: a slice counts until
    its last try is too old."""
    per_phone, per_network, seconds = LIMITS[action]
    if action == "start_helping" and not settings.turnstile_secret:
        per_network = min(per_network, WITHOUT_BOT_CHECK)
    now = int(time.time())
    until = slice_end(seconds, now)
    who = {f"net:{network(request)}": per_network} | ({f"phone:{phone}": per_phone} if phone else {})
    names = sorted(who)
    wait, whose = 0, "Too many tries."
    with tx() as c:
        # One at a time for each phone and network, or tries at the same moment would not see each other.
        c.execute("SELECT pg_advisory_xact_lock(hashtextextended(k, 0)) FROM unnest(%s::text[]) k", ([f"{action} {n}" for n in names],))
        slices = c.execute(
            """SELECT who, extract(epoch FROM until)::bigint AS until, tries FROM rate_limits
               WHERE action = %s AND who = ANY(%s) AND until > to_timestamp(%s) ORDER BY until DESC""", (action, names, now)).fetchall()
        for name, allowed in who.items():
            tries = 0
            for s in slices:
                tries += s["tries"] if s["who"] == name else 0
                if tries >= allowed:  # there is room again when this slice no longer counts
                    if s["until"] - now > wait:
                        wait = s["until"] - now
                        whose = "Too many tries." if name.startswith("phone:") else "Too many tries from your network."
                    break
        if not wait:
            c.execute("""INSERT INTO rate_limits (action, who, until) SELECT %s, k, to_timestamp(%s) FROM unnest(%s::text[]) k
                         ON CONFLICT (action, who, until) DO UPDATE SET tries = rate_limits.tries + 1""", (action, until, names))
        if now % 50 == 0:
            c.execute("DELETE FROM rate_limits WHERE until < now()")
    if wait:
        raise HTTPException(
            429, {"code": "too_many_tries", "message": f"{whose} Try again in {in_words(wait)}."}, {"Retry-After": str(wait)},
        )
