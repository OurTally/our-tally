"""What may be shown of the public change log. The hash of a row that hides something can be checked later."""
from typing import Any

from app.db import Conn, Row
from app.shown import BEING_CHECKED, FIELD
from app.waiting import NOT_OPEN


def drafts_in(c: Conn, rows: list[Row]) -> set[str | int]:
    """The elections, seats and file versions named in these audit rows that are not open yet."""
    named = {k: list({v for r in rows if isinstance(v := r["detail"].get(k), str)}) for k in ("election_id", "version_id")}
    drafts = [r["id"] for r in c.execute("SELECT id FROM elections WHERE status = 'draft'")]
    named_seats = [v for r in rows if isinstance(v := r["detail"].get("seat_id"), int)]
    seats = [r["id"] for r in c.execute("SELECT id FROM seats WHERE opened_at IS NULL AND id = ANY(%s)", (named_seats,))]
    found = c.execute(f"SELECT v.id FROM form_versions v WHERE v.id = ANY(%s) AND {NOT_OPEN}", (named["version_id"],))
    return {*drafts} & {*named["election_id"]} | {*seats} | {r["id"] for r in found}


def published(row: Row, settled: dict[str, dict[str, Row]], unsure: set[str], drafts: set[str | int]) -> Row:
    """What everyone may see of an audit row. `settled` comes from results_of and `unsure` from being_checked.
    `drafts` comes from drafts_in: such a row shows nothing but its place in the log until the seat opens.
    The stored snapshots must use this too. A row that hides something also loses its random `salt`: with it, anyone could
    try every number until the hash fits. The salt is shown again with the whole row, so the hash can still be checked."""
    version = row["detail"].get("version_id")
    if {row["detail"][k] for k in ("version_id", "election_id", "seat_id") if isinstance(row["detail"].get(k), str | int)} & drafts:
        return {}
    shown: Row = hide(row["detail"], settled.get(version, {}), None)
    if version in unsure and row["action"] != "form_not_usable" and "reason" in shown:
        shown["reason"] = None
    if shown != row["detail"]:
        shown.pop("salt", None)
    return shown


def hide(part: Any, settled: dict[str, Row], field: str | None) -> Any:
    """Replace every number whose field has no accepted answer."""
    if isinstance(part, list):
        return [hide(x, settled, field) for x in part]
    if not isinstance(part, dict):
        return part
    named = part.get("field")
    field = named if isinstance(named, str) else field
    if "mark" in part and field not in settled:
        return BEING_CHECKED
    return {k: hide(x, settled, k if FIELD.fullmatch(k) else field) for k, x in part.items()}
