"""Accepting what two AI models read alike, with the evidence for it."""
from collections.abc import Mapping

from app.checks import NOT_READ, Value
from app.db import Conn, Row, audit
from app.settling.base import (
    REGISTERED,
    doubtful,
    is_detail,
    live_tasks,
    lock_version,
    public,
    saved_rows,
    set_status,
    vote_fields,
)
from app.settling.state import update_form


def settle_ai(c: Conn, version_id: str, generation: int, values: dict[str, Value]) -> bool:
    """Accept what two different models read alike in this generation; the readings must already be saved.
    Every vote field but the registered voters must be in `values`, already settled, or waiting for people (call open_task first), so nothing can
    be forgotten. `values` may instead hold only details.
    False: nothing was accepted, because the form was replaced, restarted, already settled or is with people. Just stop.
    ValueError: the values fail a check, or no two readings support them. They should never have been sent here."""
    v = lock_version(c, version_id)
    if v is None or v["generation"] != generation or v["form_id"] is None:
        return False
    if v["station_id"] is None:
        raise ValueError("only station forms are settled; app.derived handles B and C forms")
    fields = vote_fields(c, version_id)
    if unknown := [f for f in values if f not in fields and not is_detail(f)]:
        raise ValueError(f"unknown fields: {unknown}")
    live, settled = live_tasks(c, version_id), saved_rows(c, "field_results", version_id)
    has_votes = not values or any(f in fields for f in values)  # nothing new: people may have settled every number already
    if has_votes and v["votes_status"] not in ("preprocessed", "escalated", "needs_people"):
        return False
    if has_votes and "whole_form" in live and live["whole_form"]["reason"] == "doubt":
        set_status(c, version_id, "needs_people")
        return False
    # A mark or an audit does not stop AI from reading. A number AI itself was unsure of is for people.
    new = {f: x for f, x in values.items() if f not in settled and not (f in live and live[f]["reason"] == "doubt")}
    if has_votes:
        if missing := [f for f in fields if f not in values and f not in settled and f not in live and f != REGISTERED]:
            raise ValueError(f"not read and not waiting for people: {missing}")
        read = {f: r["read"] for f, r in settled.items() if f in fields} | {f: x for f, x in new.items() if f in fields}
        # A vote that volunteers typed may be the wrong one: then it must not put the numbers in doubt that AI read alike.
        # update_form looks at the whole sum afterwards.
        read |= {f: NOT_READ for f, r in settled.items() if f.startswith("candidate_") and r["settled_by"] == "people"}
        blank = {f for f, r in settled.items() if r["mark"] != "written"}
        if bad := [f for f in doubtful(v, fields, read, blank) if f in new]:
            raise ValueError(f"these need people: {bad}")
    if new:
        readings = agreeing_readings(c, v, new)
        if not readings:
            raise ValueError("no two different models read these values in this generation")
        for f, x in new.items():
            c.execute(
                """INSERT INTO field_results (version_id, field, as_written, value, mark, settled_by, reading_ids)
                   VALUES (%s, %s, %s, %s, %s, 'ai', %s)""",
                (version_id, f, x.as_written, x.value, x.mark, readings),
            )
        audit(c, "ai", "settled",
              {"version_id": version_id, "readings": readings, "values": {f: public(x) for f, x in new.items()}})  # fmt: skip
    if has_votes:
        update_form(c, v, fields)
    return has_votes or bool(new)


def agreeing_readings(c: Conn, v: Row, values: Mapping[str, Value]) -> list[int]:
    """Two readings of this generation, by different models, that both say `values`. When the page could not be
    straightened (no gate), one of them must be from the stronger, second pass. Both must have seen the same picture,
    or one of them both pictures. Two readings of the second pass never count together. The look after a report
    ("marked") is never evidence. Empty: there are no two."""
    readings = c.execute(
        """SELECT id, model, pass, raw->>'picture' AS picture FROM readings
           WHERE version_id = %s AND generation = %s AND pass IN ('first_pass', 'second_pass')
             AND raw->>'picture' IN ('prepared', 'original', 'normalized', 'both') AND NOT raw ? 'unusable' ORDER BY id""",
        (v["id"], v["generation"]),
    ).fetchall()
    seen: dict[int, dict[str, Value]] = {r["id"]: {} for r in readings}
    for x in c.execute("SELECT * FROM reading_values WHERE reading_id = ANY(%s)", (list(seen),)):
        seen[x["reading_id"]][x["field"]] = Value(x["as_written"], x["value"], x["mark"])

    def same(a: Value | None, b: Value) -> bool:
        text = b.mark == "written" and b.value is None  # a detail in words
        return a is not None and a.says == b.says and (not text or a.as_written == b.as_written)

    support = [r for r in readings if all(same(seen[r["id"]].get(f), x) for f, x in values.items())]
    for i, a in enumerate(support):
        for b in support[i + 1 :]:
            same_view = a["picture"] == b["picture"] or "both" in (a["picture"], b["picture"])
            strong = [r["pass"] for r in (a, b)].count("second_pass")
            if same_view and strong < 2 and a["model"] != b["model"] and (v["prep"].get("gate") or strong):
                return [a["id"], b["id"]]
    return []


def ai_saw(c: Conn, task_id: str, answer: Mapping[str, Row]) -> bool | None:
    """Did some AI reading of this generation contain this answer? None: no reading says anything about these fields,
    so there is nothing to compare. For a whole form, one number that no reading contained makes it False."""
    read = c.execute(
        """SELECT x.field, x.as_written, x.value, x.mark FROM tasks t JOIN form_versions v ON v.id = t.version_id
             JOIN readings r ON r.version_id = v.id AND r.generation = v.generation JOIN reading_values x ON x.reading_id = r.id
           WHERE t.id = %s AND x.field = ANY(%s) AND x.mark <> 'unreadable'""",
        (task_id, list(answer)),
    ).fetchall()
    fields = {x["field"] for x in read}
    seen = {(x["field"], _compared(x)) for x in read}
    return all((f, _compared(x)) in seen for f, x in answer.items() if f in fields) if fields else None


def _compared(x: Row) -> tuple[tuple[int | None, str], str]:
    """What makes two values the same: what they say, or the text when it is not a number."""
    text = x["as_written"].upper() if x["mark"] == "written" and x["value"] is None else ""
    return Value(x["as_written"], x["value"], x["mark"]).says, text
