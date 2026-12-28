"""Opening seats in tests that write an election straight to the tables, without an admin."""
from app.db import Conn

SEATS = """UPDATE seats s SET opened_at = now() WHERE election_id = %s AND opened_at IS NULL
           AND EXISTS (SELECT 1 FROM candidates WHERE seat_id = s.id)"""


def open_seats(c: Conn, election: str) -> None:
    """Every seat with candidates. A test's draft stays a draft, so that its stations are not in the way of other tests."""
    was = c.execute("SELECT status FROM elections WHERE id = %s FOR UPDATE", (election,)).fetchone()
    assert was
    c.execute("UPDATE elections SET status = 'open' WHERE id = %s", (election,))
    c.execute(SEATS, (election,))
    c.execute("UPDATE elections SET status = %s WHERE id = %s", (was["status"], election))
