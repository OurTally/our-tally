"""Elections whose votes the AI agreed on, for the tests of app/sampling.py."""
import hashlib

from settle_kit import Place, n, one, people, read_by, settle_ai, tasks, version, votes

from app import sampling
from app.db import Row, tx

CHECKED = votes().keys() - {"objected", "disputed", "registered"}
VOTE_FIELDS = len(CHECKED)  # asked about on each form of these tests


class Election(Place):
    """Stations whose votes the AI agreed on. `forms` of them are in the random sample."""

    def __init__(self, stations: int, forms: int, room: int = 600, counted: int | None = None, **changes: int) -> None:
        super().__init__(stations)
        with tx() as c:
            c.execute("UPDATE tasks SET state = 'cancelled' WHERE reason = 'audit' AND state = 'open'")  # of other tests
            c.execute("UPDATE elections SET status = 'open' WHERE id = %s", (self.election,))
            c.execute("UPDATE settings SET value = %s::text::jsonb WHERE key = 'sample_forms'", (forms,))
            c.execute("UPDATE settings SET value = %s::text::jsonb WHERE key = 'checks_open'", (room,))
            sampling.promise(c, self.election)
            for v in self.versions[:counted]:
                assert settle_ai(c, v, 1, votes(**{f: n(x) for f, x in changes.items()}))

    def ask(self) -> int:
        return sampling.ask_people(self.election)

    def trouble(self, *fields: str) -> None:
        """One reading of every counted form saw something else in these fields."""
        with tx() as c:
            for v in self.versions:
                if version(v)["votes_status"] == "ai_agreed":
                    read_by(c, v, 1, "b", {f: n(999) for f in fields}, picture="original")

    def ranked(self) -> list[str]:
        """The versions in the random order, worked out again as anyone can once the seed is public."""
        with tx() as c:
            seed = one(c, "SELECT seed FROM sampling WHERE election_id = %s", self.election)["seed"]
        rank = {code: hashlib.sha256(f"{seed} mca {code}".encode()).hexdigest() for code in self.codes}
        return [v for _, v in sorted(zip((rank[code] for code in self.codes), self.versions, strict=True))]

    def asked(self) -> dict[str, set[int]]:
        """The priorities of the open checks of each version."""
        return {v: found for v in self.versions if (found := {t["priority"] for t in tasks(v).values()})}

    def rate(self) -> Row:
        with tx() as c:
            [row] = sampling.error_rate(c, self.election)
        return row


def confirm(v: str, **changes: int) -> None:
    for f, x in votes(**{f: n(x) for f, x in changes.items()}).items():
        if f in tasks(v):
            people(v, f, x)
