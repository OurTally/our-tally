"""The database itself refuses AI evidence that app/settling/readings.py would refuse, also when the app is not asked."""
import psycopg
import pytest
from psycopg.types.json import Jsonb
from settle_kit import n, place, read_by, v

from app.db import tx

__all__ = ["place", "v"]
FIRST, SECOND = "first_pass", "second_pass"


@pytest.mark.parametrize(("a", "b", "gate", "unusable", "fits"), [
    ((FIRST, "prepared"), (FIRST, "prepared"), True, False, True),
    ((FIRST, "prepared"), (SECOND, "both"), True, False, True),
    ((FIRST, "original"), (SECOND, "both"), False, False, True),
    ((SECOND, "both"), (SECOND, "both"), True, False, False),
    ((FIRST, "prepared"), (FIRST, "original"), True, False, False),
    ((FIRST, "original"), (FIRST, "original"), False, False, False),
    ((FIRST, "original"), (FIRST, "original"), None, False, False),
    (("ocr", "prepared"), (FIRST, "prepared"), True, False, False),
    ((FIRST, "prepared"), (FIRST, "prepared"), True, True, False),
    ((FIRST, "marked"), (SECOND, "both"), True, False, False),
])
def test_only_two_readings_that_may_count_together(
    v: str, a: tuple[str, str], b: tuple[str, str], gate: bool | None, unusable: bool, fits: bool
) -> None:
    with tx() as c:
        c.execute("UPDATE form_versions SET prep = %s WHERE id = %s", (Jsonb({} if gate is None else {"gate": gate}), v))
        both = [read_by(c, v, 1, model, {"rejected": n(4)}, step, picture) for model, (step, picture) in (("a", a), ("b", b))]
        if unusable:
            c.execute("""INSERT INTO readings (version_id, generation, pass, model, prompt_sha, images_sha, raw)
                         VALUES (%s, 1, 'first_pass', 'c', 'p', 'i', '{"picture": "prepared", "unusable": "cut off"}')""", (v,))
            both[1] = int(c.execute("""INSERT INTO reading_values (reading_id, field, as_written, value, mark)
                                       SELECT id, 'rejected', '4', 4, 'written' FROM readings WHERE version_id = %s AND model = 'c'
                                       RETURNING reading_id""", (v,)).fetchall()[0]["reading_id"])
        insert = """INSERT INTO field_results (version_id, field, as_written, value, mark, settled_by, reading_ids)
                    VALUES (%s, 'rejected', '4', 4, 'written', 'ai', %s)"""
        if fits:
            c.execute(insert, (v, both))
        else:
            with pytest.raises(psycopg.errors.CheckViolation, match="does not support"), c.transaction():
                c.execute(insert, (v, both))
        c.rollback()
