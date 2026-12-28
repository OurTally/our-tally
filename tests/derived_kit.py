"""A ward (B) form over stations of our own."""

import pytest
from settle_kit import (
    Place,
    n,
    settle_ai,
    votes,
)

from app import derived
from app.checks import Value
from app.db import tx

DASH = Value("-", None, "dash_only")
CELLS = ("registered", "candidate_1", "candidate_2", "valid", "rejected")


def row(*numbers: int, **changes: Value) -> dict[str, Value]:
    return dict(zip(CELLS, map(n, numbers or (200, 60, 40, 100, 3)), strict=True)) | changes


class Ward(Place):
    """Stations with settled A forms, and a ward (B) form."""

    def __init__(self, settled: int = 2, stations: int = 2) -> None:
        super().__init__(stations)
        with tx() as c:
            self.b_form = self.form(c, "36B", area=self.ward)
            self.b = self.publish(c, self.b_form)
            for v in self.versions[:settled]:
                assert settle_ai(c, v, 1, votes())

    def rows(self, first: dict[str, Value] | None = None) -> list[tuple[str, dict[str, Value]]]:
        return [(self.codes[0], first or row()), (self.codes[1], row()), ("total", row(400, 120, 80, 200, 6))]

    def read(self, rows: list[tuple[str, dict[str, Value]]]) -> list[str]:
        with tx() as c:
            found = derived.store_rows(c, self.b, rows)
            derived.compare_form(c, self.b)
        return found

    def compared(self) -> dict[str, tuple[str, list[str]]]:
        with tx() as c:
            rows = c.execute("SELECT * FROM comparisons WHERE version_id = %s", (self.b,)).fetchall()
        return {r["row_code"]: (r["result"], r["differing"]) for r in rows}

    def confirmed(self) -> bool:
        with tx() as c:
            return derived.form_confirmed(c, self.b)


@pytest.fixture
def ward() -> Ward:
    return Ward()
