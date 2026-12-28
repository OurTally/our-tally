"""What a setup change that waits for an admin would do: every row, as it is now and as it would be."""
from app.db import Conn, Row
from app.errors import Problem
from app.setup_kinds import KINDS

PARENT = """SELECT a.code, a.name, p.code AS {parent}_code FROM areas a JOIN areas p ON p.id = a.parent_id
  WHERE a.election_id = %(e)s AND a.kind = '{kind}'"""
# Each gives the present rows in the shape in which they are sent.
NOW = {
    "election": "SELECT name, held_on::text FROM elections WHERE id = %(e)s",
    "counties": "SELECT code, name FROM areas WHERE election_id = %(e)s AND kind = 'county'",
    "constituencies": PARENT.format(parent="county", kind="constituency"),
    "wards": PARENT.format(parent="constituency", kind="ward"),
    "polling-stations": """SELECT s.code, w.code AS ward_code, s.centre_code, s.centre_name, s.stream, s.registered_voters
      FROM stations s JOIN areas w ON w.id = s.ward_id WHERE s.election_id = %(e)s""",
    "seats": """SELECT s.office::text, s.area_kind::text, a.code AS area_code, s.station_form_type AS form_type
      FROM seats s JOIN areas a ON a.id = s.area_id WHERE s.election_id = %(e)s""",
    "candidates": """SELECT s.office::text, a.code AS area_code, k.ballot_order, k.name, k.party FROM candidates k
      JOIN seats s ON s.id = k.seat_id JOIN areas a ON a.id = s.area_id WHERE s.election_id = %(e)s""",
}


def show_change(c: Conn, change_id: str) -> Row:
    """`old` is what is stored now, or null for a new row. After a decision it says nothing any more, so it is left out."""
    change = c.execute("""SELECT id, election_id, kind, sent_by, created_at, state, reason, decided_at, payload FROM setup_changes
                          WHERE id = %s""", (change_id,)).fetchone()
    if not change:
        raise Problem(404, "not_found", "No such change.")
    payload, kind = change.pop("payload"), change["kind"]
    sent = [payload] if kind == "election" else payload
    rows: list[Row] = [{"row": n, "new": new} for n, new in enumerate(sent)]
    if change["state"] == "waiting":
        key = KINDS[kind].key if kind in KINDS else ()
        now = {tuple(r[k] for k in key): r for r in _present(c, change["election_id"], kind, key, sent)}
        for r in rows:
            r["old"] = now.get(tuple(r["new"][k] for k in key))
            r["changed"] = r["old"] != r["new"]
    return change | {"rows": rows}


def _present(c: Conn, election_id: str, kind: str, key: tuple[str, ...], sent: list[Row]) -> list[Row]:
    if not key:
        return c.execute(NOW[kind], {"e": election_id}).fetchall()
    return c.execute(f"SELECT * FROM ({NOW[kind]}) q WHERE {key[-1]} = ANY(%(some)s)",
                     {"e": election_id, "some": list({r[key[-1]] for r in sent})}).fetchall()
