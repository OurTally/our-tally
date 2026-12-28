"""Load numbers that two staff read on the paper, as test numbers for new volunteers: python -m app.checked_numbers load FILE

Volunteers' answers count only after some test numbers, and at first nothing else can prove one. So the staff read forms
of an earlier election, already stored here, each on their own. FILE is a CSV, or - for standard input:
    sha256,field,value,mark,checked_by,also_checked_by
`sha256` is the hash of the form's file, `mark` is written or blank (then without a value), and the last two are the
handles of two different staff. One bad line refuses the whole file. The public log tells how many numbers were loaded
and the hash of the file, never which numbers: volunteers could read it. app/known.py makes the test items."""
import argparse
import csv
import io
import sys

from app import known, settle
from app.db import Conn, Row, audit, pool, tx
from app.storage import sha256
from app.upkeep import KNOWN_ITEMS

COLUMNS = ["sha256", "field", "value", "mark", "checked_by", "also_checked_by"]


def load(c: Conn, data: bytes) -> tuple[int, int]:
    """Save every number of the file. Returns how many are new, and on how many forms. ValueError lists what is wrong."""
    rows = csv.DictReader(io.StringIO(data.decode("utf-8-sig")))
    if rows.fieldnames != COLUMNS:
        raise ValueError(f"The first line must be: {','.join(COLUMNS)}")
    staff = {r["handle"]: r["id"] for r in c.execute("SELECT handle, id FROM staff WHERE NOT suspended")}
    wrong, forms = [], set()
    new = 0
    for line, row in enumerate(rows, 2):
        try:
            version_id, value = _check(c, row, staff)
            saved = c.execute(
                """INSERT INTO checked_numbers (version_id, field, value, mark, checked_by, also_checked_by)
                   VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (version_id, field) DO NOTHING""",
                (version_id, row["field"], value, row["mark"], staff[row["checked_by"]], staff[row["also_checked_by"]])).rowcount
        except ValueError as e:
            wrong.append(f"line {line}: {e}")
            continue
        new += saved
        forms.update([version_id] if saved else [])
    if wrong:
        raise ValueError("\n".join(wrong))
    if new:
        audit(c, "command line", "checked_numbers_loaded", {"numbers": new, "forms": len(forms), "sha256_of_file": sha256(data)})
    return new, len(forms)


def _check(c: Conn, row: Row, staff: dict[str, str]) -> tuple[str, int | None]:
    """The version and the value, if this line may be used."""
    if None in row or None in row.values():
        raise ValueError(f"it does not have {len(COLUMNS)} columns")
    if strangers := [row[k] for k in ("checked_by", "also_checked_by") if row[k] not in staff]:
        raise ValueError(f"not a member of staff: {', '.join(strangers)}")
    if row["checked_by"] == row["also_checked_by"]:
        raise ValueError("two different people must have read it")
    text = row["value"]
    if (row["mark"], text != "") not in (("written", True), ("blank", False)):
        raise ValueError("it must be written with a value, or blank without one")
    if text and not (text.isascii() and text.isdigit() and len(text) <= 9):
        raise ValueError(f"not a number: {text}")
    value = int(text) if text else None
    v = c.execute(
        """SELECT v.id, e.status, coalesce((v.prep->>'gate')::boolean AND v.prep->'crops' ? %(f)s, false) AS clear,
             r.field IS NOT NULL AND (r.value, r.mark::text) IS DISTINCT FROM (%(value)s::int, %(mark)s) AS settled_differently,
             k.field IS NOT NULL AND (k.value, k.mark::text) IS DISTINCT FROM (%(value)s::int, %(mark)s) AS loaded_differently
           FROM form_versions v JOIN forms f ON f.current_version_id = v.id AND f.station_id IS NOT NULL
           JOIN elections e ON e.id = f.election_id LEFT JOIN field_results r ON r.version_id = v.id AND r.field = %(f)s
           LEFT JOIN checked_numbers k ON k.version_id = v.id AND k.field = %(f)s WHERE v.sha256 = %(sha)s""",
        {"f": row["field"], "value": value, "mark": row["mark"], "sha": row["sha256"]}).fetchone()
    if v is None:
        raise ValueError("no station form uses this file now")
    if v["status"] != "closed":
        raise ValueError("only forms of an earlier, closed election can be used")
    if row["field"] not in settle.vote_fields(c, v["id"]):
        raise ValueError(f"this form has no number called {row['field']}")
    if v["settled_differently"]:
        raise ValueError(f"{row['field']} was settled as another number. Look at the form again")
    if v["loaded_differently"]:
        raise ValueError(f"{row['field']} was loaded before as another number")
    if not v["clear"]:
        raise ValueError(f"we have no clear close-up of {row['field']}, so nobody can be asked about it")
    return v["id"], value


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.checked_numbers")
    parser.add_argument("command", choices=["load"])
    parser.add_argument("file", help="a CSV file, or - for standard input")
    file = parser.parse_args().file
    if file == "-":
        data = sys.stdin.buffer.read()
    else:
        with open(file, "rb") as f:
            data = f.read()
    try:
        with tx() as c:
            new, forms = load(c, data)
            added = known.make_known_items(c, KNOWN_ITEMS)[1]
    except ValueError as e:
        sys.exit(f"Nothing was loaded.\n{e}")
    finally:
        pool.close()
    print(f"{new} new numbers on {forms} forms were loaded. {added} test items were added.")


if __name__ == "__main__":
    main()
