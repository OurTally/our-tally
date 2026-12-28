"""The newer results that GET /results/stream sends along with their number, so that a page need not ask for them."""
from typing import Any

from pydantic_core import to_json

from app.routes import public
from app.setup_kinds import Office
from app.shown import one, snapshot

FEW = 13  # areas. A longer list the page asks for itself, at most every 5 minutes


def news_of(election: str, seat: int, office: Office) -> str:
    """The reply of /results, and the areas inside the place that votes for this seat when they are few. JSON, to put behind
    the other fields of the message."""
    found: dict[str, Any] = {"results": public.results(election, seat)}
    if office not in ("president", "mca"):
        with snapshot() as c:
            home = one(c, "seat", "SELECT area_id FROM seats WHERE id = %s", (seat,))["area_id"]
        inside = public.areas(election, parent=home, office=office, cursor="", limit=2000)
        if len(inside["items"]) < FEW:
            found["areas"] = inside
    return ", " + to_json(found).decode()[1:-1]
