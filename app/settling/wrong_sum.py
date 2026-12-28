"""An officer who added wrongly: every AI reading saw the same numbers, and the candidates' votes do not make the total."""
from collections.abc import Mapping

from psycopg.types.json import Jsonb

from app import checks
from app.checks import Value
from app.db import Conn, Row, audit
from app.settling.asking import is_report
from app.settling.base import doubtful, is_rejected, live_tasks, lock_version, saved_rows, sum_figures, vote_fields
from app.settling.readings import agreeing_readings, settle_ai


def settle_wrong_sum(c: Conn, version_id: str, printed: Mapping[str, Value] | None = None) -> bool:
    """Tally the candidates' votes, as IEBC does: the total is what they add up to, whatever the officer wrote. That stays
    as written, with the flag `sums_differ`. It takes two models that read both pictures alike, and no digit that may be
    lost. With less than that, IEBC's B form must print the same votes (`printed`): then the flag `iebc_votes_used` says
    that this form is no check on IEBC any more. False: nothing changed, people decide.
    Evidence: 18 forms of three by-elections with a wrong sum that AI read alike. IEBC's constituency forms had the same
    votes for every candidate on all 18."""
    found = _only_the_sum(c, version_id)
    if found is None:
        return False
    v, read, tasks = found
    ours = {f: x for f, x in read.items() if f.startswith("candidate_")}
    sure = _seen_four_ways(c, v) and not checks.digit_may_be_lost(read, v["prep"].get("ink_at_border", ours))
    if printed is None and not sure:
        return False
    if printed is not None and (any(f not in printed or printed[f].value != x.value for f, x in ours.items()) or (
            "valid" not in printed or printed["valid"].value != checks.votes_cast(ours))):
        return False
    ids = [t["id"] for t in tasks]
    c.execute("UPDATE tasks SET state = 'cancelled', closed_at = now() WHERE id = ANY(%s)", (ids,))
    c.execute("UPDATE claims SET state = 'not_needed' WHERE task_id = ANY(%s) AND state = 'active'", (ids,))
    c.execute("UPDATE form_versions SET prep = prep || %s WHERE id = %s",
              (Jsonb({"wrong_sum": sum_figures(read), "iebc_votes_used": printed is not None}), version_id))
    audit(c, "system", "wrong_sum_accepted", {"version_id": version_id, "reason":
          "The officer's total is wrong. Every AI reading saw the same votes" + (", and IEBC's form has them too." if printed else ".")})  # fmt: skip
    return settle_ai(c, version_id, v["generation"], read)


def _seen_four_ways(c: Conn, v: Row) -> bool:
    """Two models, each with both pictures of a page that could be straightened."""
    n = c.execute("""SELECT count(DISTINCT (model, raw->>'picture')) AS n FROM readings WHERE version_id = %s AND generation = %s
                     AND pass = 'first_pass' AND raw->>'picture' IN ('prepared', 'original') AND NOT raw ? 'unusable'""",
                  (v["id"], v["generation"])).fetchone()  # fmt: skip
    return bool(v["prep"].get("gate") and n and n["n"] >= 4)


def leave_to_reviewer(c: Conn, version_id: str) -> None:
    """No volunteer can help when only the officer's sum is wrong. A reviewer may decide before the B form does.
    A digit that nobody saw would look the same, so where one may be lost, volunteers are asked."""
    found = _only_the_sum(c, version_id)
    if found and not checks.digit_may_be_lost(found[1], found[0]["prep"].get("ink_at_border", found[1])):
        c.execute("UPDATE tasks SET state = 'reviewer' WHERE id = ANY(%s)", ([t["id"] for t in found[2]],))


def _only_the_sum(c: Conn, version_id: str) -> tuple[Row, dict[str, Value], list[Row]] | None:
    """The version, the votes and totals as every reading saw them, and the open questions about them. None when anything
    but the officer's sum is in doubt, or when a person answered, marked or decided something that says otherwise."""
    v = lock_version(c, version_id)
    if v is None or is_rejected(v) or v["votes_status"] != "needs_people" or v["station_id"] is None:
        return None
    fields, live = vote_fields(c, version_id), live_tasks(c, version_id)
    about = [f for f in fields if f.startswith("candidate_") or f in ("total", "valid")]
    asked = [live[f] for f in about if f in live]
    if not asked or {"whole_form", "station"} & live.keys() or saved_rows(c, "proposed_results", version_id):
        return None
    if any(t["reason"] != "doubt" or t["disputed"] or is_report(c, t) for t in asked):
        return None
    seen: dict[str, set[tuple[int | None, str]]] = {f: set() for f in about}
    read: dict[str, Value] = {}
    for x in c.execute("""SELECT x.* FROM readings r JOIN reading_values x ON x.reading_id = r.id WHERE r.version_id = %s
                          AND r.generation = %s AND r.pass IN ('first_pass', 'second_pass') AND x.field = ANY(%s)
                          AND r.raw->>'picture' IN ('prepared', 'original', 'normalized', 'both') AND NOT r.raw ? 'unusable' ORDER BY r.id""",
                       (version_id, v["generation"], about)):  # fmt: skip
        value = Value(x["as_written"], x["value"], x["mark"])
        seen[x["field"]].add(value.says)
        read.setdefault(x["field"], value)
    settled = saved_rows(c, "field_results", version_id)
    if any(len(s) != 1 for s in seen.values()) or any(f in settled and settled[f]["read"].says != read[f].says for f in about):
        return None
    for k in c.execute("""SELECT t.field, k.state, k.answer->t.field AS typed FROM claims k JOIN tasks t ON t.id = k.task_id
                          WHERE t.id = ANY(%s) AND k.state IN ('answered', 'flagged')""", ([t["id"] for t in asked],)):  # fmt: skip
        if k["state"] == "flagged" or Value(k["typed"]["as_written"], k["typed"]["value"], k["typed"]["mark"]).says != read[k["field"]].says:
            return None
    if checks.votes_cast(read) is None or "sums_differ" not in checks.faults(read, v["register"]):
        return None
    accepted = v | {"prep": v["prep"] | {"wrong_sum": sum_figures(read)}}
    known = {f: r["read"] for f, r in settled.items() if f in fields} | read
    if {*about} & {*doubtful(accepted, fields, known, [f for f, x in known.items() if x.mark != "written" and f in settled])}:
        return None
    new = {f: x for f, x in read.items() if f not in settled}
    return (v, read, asked) if agreeing_readings(c, v, new) else None
