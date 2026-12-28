"""Visits by helpers and staff, kept to spot abuse and to sign staff out. No names, addresses or full browser details:
only keyed hashes of the network and browser, and a rough device such as "Android phone". People who only read results are not tracked."""
from fastapi import Request

from app.db import Conn
from app.limits import keyed, network

QUIET = "30 minutes"  # a helper who returns after this long starts a new session
KEEP = "90 days"


def device(request: Request) -> str:
    agent = request.headers.get("user-agent", "")
    for mark, name in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Windows", "Windows"),
                       ("Mac OS", "Mac"), ("Linux", "Linux")):
        if mark in agent:
            return f"{name} phone" if name == "Android" and "Mobile" in agent else name
    return "unknown"


def touch(c: Conn, request: Request, helper_id: str) -> str:
    """The helper's current session, or a new one after a quiet spell or a change of network or browser."""
    c.execute("SELECT 1 FROM helpers WHERE id = %s FOR UPDATE", (helper_id,))
    where = (helper_id, network(request), keyed("agent:" + request.headers.get("user-agent", "")))
    row = c.execute(
        f"""UPDATE helper_sessions SET last_seen_at = now() WHERE id = (SELECT id FROM helper_sessions
              WHERE helper_id = %s AND network_sha = %s AND agent_sha = %s AND last_seen_at > now() - interval '{QUIET}'
              ORDER BY last_seen_at DESC LIMIT 1) RETURNING id""",
        where,
    ).fetchone() or c.execute(
        "INSERT INTO helper_sessions (helper_id, network_sha, agent_sha, wide_sha, device) VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (*where, network(request, wide=True), device(request)),
    ).fetchone()
    assert row
    return str(row["id"])


def forget_old(c: Conn) -> None:
    """Run daily. Answers stay; only the visit records go."""
    c.execute(f"UPDATE claims SET session_id = NULL WHERE session_id IN "
              f"(SELECT id FROM helper_sessions WHERE last_seen_at < now() - interval '{KEEP}')")
    c.execute(f"DELETE FROM helper_sessions WHERE last_seen_at < now() - interval '{KEEP}'")
    c.execute(f"DELETE FROM staff_sessions WHERE last_seen_at < now() - interval '{KEEP}'")
