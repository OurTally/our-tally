"""Forms that add up other forms, row by row beside our own numbers."""

from fastapi import APIRouter

from app.db import Conn, Row
from app.errors import Problem
from app.routes.forms import find_form
from app.routes.reads import Cursor, Id, Limit, public_reads
from app.shown import (
    BEING_CHECKED,
    PUBLIC_FORM,
    UNDER,
    cell,
    election_exists,
    one,
    page,
    results_of,
    snapshot,
)

router = APIRouter()
reads = public_reads()

ROWS = """SELECT x.version_id, x.row_code, x.result, x.differing, coalesce(d.cells, '{}') AS cells, f.id AS form_id,
    f.form_type, af.id AS station_form_id, coalesce(x.a_version_id, af.current_version_id) AS a_version,
    CASE WHEN st.id IS NOT NULL THEN jsonb_build_object('id', st.id, 'code', st.code, 'name', st.centre_name,
      'stream', st.stream) END AS station, x.version_id || '|' || x.row_code AS place
  FROM comparisons x JOIN forms f ON f.current_version_id = x.version_id
  LEFT JOIN derived_rows d ON d.version_id = x.version_id AND d.row_code = x.row_code
  LEFT JOIN stations st ON st.election_id = f.election_id AND st.code = left(x.row_code, 15)
  LEFT JOIN forms af ON af.seat_id = f.seat_id AND af.station_id = st.id"""


# Without this, an empty list of rows would look like "no differences". Needs `v`.
TABLE_STATE = """CASE WHEN EXISTS (SELECT 1 FROM derived_rows WHERE version_id = v.id) THEN 'read'
    WHEN v.failed_reason IS NOT NULL THEN 'could_not_be_read' ELSE 'waiting' END"""


def compared(c: Conn, rows: list[Row]) -> list[Row]:
    """Add our own numbers. While ours is being checked, the printed one is hidden too: it would give the answer away."""
    settled = results_of(c, [r["a_version"] for r in rows if r["a_version"]])
    for r in rows:
        version = r.pop("a_version")
        ours = settled[version] if version else {}
        # The result says "matches" though the valid votes differ: our form's total includes the rejected votes.
        r["total_includes_rejected"] = (r["result"] == "matches" and "valid" in ours and "rejected" in ours and (ours["rejected"]["value"] or 0) > 1
                                        and (r["cells"]["valid"]["value"] or 0) + ours["rejected"]["value"] == ours["valid"]["value"])
        r["ours"] = {f: cell(ours.get(f)) for f in r["cells"]} if version else {}
        if version:
            r["cells"] = {f: v if f in ours else BEING_CHECKED for f, v in r["cells"].items()}
    return rows


@reads.get("/forms/{form_id}/comparison")
def comparison(form_id: str, cursor: Cursor = "", limit: Limit = 1000) -> Row:
    with snapshot() as c:
        f = find_form(c, form_id)
        if f["form_type"].endswith("A"):
            raise Problem(404, "not_derived", "Only forms that add up other forms can be compared.")
        table = one(c, "form", f"SELECT {TABLE_STATE} AS state FROM form_versions v WHERE v.id = %s", (f["version"],))
        rows = c.execute(f"{ROWS} WHERE f.id = %s AND x.row_code > %s ORDER BY x.row_code LIMIT %s",
                         (form_id, cursor, limit + 1)).fetchall()
        return {"form_id": form_id, "table_state": table["state"], "flags": f["flags"],
                **page(compared(c, rows), limit, "row_code", "rows")}


@reads.get("/elections/{election_id}/differences")
def differences(election_id: str, area: Id | None = None, cursor: Cursor = "|", limit: Limit = 200) -> Row:
    """`not_compared` counts the forms there whose table is not read yet or could not be read: they have no rows here."""
    version, _, row_code = cursor.partition("|")
    with snapshot() as c:
        election_exists(c, election_id)
        rows = c.execute(
            f"""{UNDER} {ROWS} WHERE f.election_id = %(e)s
                  AND x.result IN ('differs', 'station_form_missing', 'station_not_listed')
                  AND (x.version_id, x.row_code) > (%(version)s, %(row_code)s) AND (%(area)s::bigint IS NULL
                    OR f.area_id IN (SELECT id FROM under) OR st.ward_id IN (SELECT id FROM under))
                ORDER BY x.version_id, x.row_code LIMIT %(n)s""",
            {"e": election_id, "area": area, "version": version, "row_code": row_code, "n": limit + 1}).fetchall()
        states = c.execute(
            f"""{UNDER} SELECT state, count(*) AS n FROM (SELECT {TABLE_STATE} AS state FROM forms f
                  JOIN form_versions v ON v.id = f.current_version_id WHERE f.election_id = %(e)s AND f.area_id IS NOT NULL AND {PUBLIC_FORM}
                  AND (%(area)s::bigint IS NULL OR f.area_id IN (SELECT id FROM under))) x GROUP BY 1""",
            {"e": election_id, "area": area}).fetchall()
        found = {r["state"]: r["n"] for r in states}
        return {**page(compared(c, rows), limit, "place"),
                "not_compared": {k: found.get(k, 0) for k in ("waiting", "could_not_be_read")}}


router.include_router(reads)
