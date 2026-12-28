"""Queue 3: a stronger model gets the original and the prepared picture together, then people decide what is still in
doubt. When someone marks a settled number as wrong, the model only looks again and leaves a note for staff."""
import logging
from typing import Any

from procrastinate import JobContext
from psycopg.types.json import Jsonb

from app import settle, storage
from app.checks import NOT_READ, Value
from app.db import Conn, Row, tx
from app.jobs import RETRY, queue
from app.settling.base import REGISTERED
from app.settling.filling import fill
from app.workers import images, prompts
from app.workers.agreeing import accept, paper_is_wrong, read_form, saved_readings, weigh
from app.workers.form import Form, load, note, still
from app.workers.openrouter import FREE, CallFailed, Model, Paused, PermanentError, TryAgain
from app.workers.questions import both_question, parts, station_table_question
from app.workers.reading import SECOND, Question, Values, ask
from app.workers.spending import NoAnswers
from app.workers.steps import run_step
from app.workers.tables import open_parts, settle_table

log = logging.getLogger("ourtally.workers")


@queue.task(name="second_pass", queue="second_pass", retry=RETRY, pass_context=True)
def second_pass(context: JobContext, version_id: str, generation: int) -> None:
    run_step("second_pass", context, version_id, generation, step)


def step(version_id: str, generation: int) -> None:
    form = load(version_id, generation, ["escalated", "needs_people", *settle.COUNTED])
    if form is None:
        return
    if form.status != "escalated":
        look_again(form)
    elif form.form_type.endswith("A"):
        read_again(form)
    else:
        read_table_again(form)


# Station forms -----------------------------------------------------------------------------------------------
def read_again(form: Form) -> None:
    """Ask the stronger models one after another, until nothing is in doubt. None when only the paper is wrong."""
    first = saved_readings(form, read_form(form))
    values, unsure = weigh(form, first)
    disputed = [f for f in form.fields if f in unsure and f in form.prep["boxes"]]
    q = both_question(form)
    enough = {REGISTERED} if form.prep["gate"] else {REGISTERED, "total"}  # without an ink check no AI can settle it
    for model in () if paper_is_wrong(form, first) else SECOND:
        try:
            there = answered(form, model, q)
        except NoAnswers as e:  # people can read these boxes now, sooner than the model can be asked again
            log.warning("%s passed over for %s: %s", model.name, form.version_id, e)
            continue
        if there:
            values, unsure = weigh(form, saved_readings(form, read_form(form)))
            if unsure <= enough:
                break
    with tx() as c:
        if still(c, form):  # a note for staff: it never counts as a reading and never settles anything
            note(c, form, evidence={f: {"writing": f not in form.prep["empty_boxes"]} for f in disputed})
    accept(form, values, unsure)
    fill(form.version_id)  # when IEBC's B form is here already


def answered[T](form: Form, model: Model, q: Question[T]) -> bool:
    """The answer is saved. A model that cannot read this form is passed over."""
    try:
        ask(form, "second_pass", model, q)
    except PermanentError as e:
        log.warning("%s passed over for %s: %s", model.name, form.version_id, e)
        return False
    return True


# B forms -----------------------------------------------------------------------------------------------------
def read_table_again(form: Form) -> None:
    for model in SECOND:
        if parts(form):
            for part in open_parts(form):
                answered(form, model, station_table_question(form, "prepared", "second", part))
        else:
            answered(form, model, station_table_question(form, "both", "second"))
        if settle_table(form):
            return
    if settle_table(form, last=True):
        return
    with tx() as c:
        if still(c, form):
            c.execute("UPDATE form_versions SET failed_reason = %s WHERE id = %s AND failed_reason IS NULL",
                      ("the readings of the station table do not agree", form.version_id))
            settle.open_task(c, form.version_id, "whole_form", "whole_form", "doubt", generation=form.generation)


# Marked as wrong ----------------------------------------------------------------------------------------------
def look_again(form: Form) -> None:
    """Read the marked fields once more and note what was seen. Never settles, closes or changes anything counted.
    Paid for at most once for each generation. The tasks go on to helpers when it is done or given up."""
    marks = start_look(form)
    if not marks:
        return
    fields = [f for f in form.fields if any(f in wanted(form, t) for t in marks)]
    ask_station = any("station" in wanted(form, t) for t in marks)
    seen: Values = {}
    try:
        seen = ask(form, "second_pass", SECOND[0], look_question(form, fields, ask_station))
    except (Paused, TryAgain) as e:
        if e.usage == FREE:  # nothing was charged, so this may be tried again
            with tx() as c:
                if still(c, form, moved_on_is_fine=True):
                    note(c, form, looked_again=False)
            raise
    except CallFailed:
        pass
    with tx() as c:
        if still(c, form, moved_on_is_fine=True):
            for t in marks:
                save_look(c, form, t, {f: seen[f] for f in wanted(form, t) if f in seen})


def start_look(form: Form) -> list[Row]:
    """The waiting marks, but only the first time for each generation, so that marks cannot run up the bill. Later ones
    go straight on to helpers."""
    with tx() as c:
        v = still(c, form, moved_on_is_fine=True)
        if v is None:
            return []
        marks = c.execute("""SELECT id, kind, field FROM tasks WHERE version_id = %s AND ai_look = 'waiting'
                             AND state IN ('open', 'reviewer') ORDER BY id""", (form.version_id,)).fetchall()
        if v["prep"].get("looked_again"):
            c.execute("UPDATE tasks SET ai_look = 'gave_up' WHERE id = ANY(%s)", ([t["id"] for t in marks],))
            return []
        if marks:
            note(c, form, looked_again=True)
        return marks


def wanted(form: Form, task: Row) -> list[str]:
    return [*form.fields, "station"] if task["kind"] == "whole_form" else [task["field"]]


def look_question(form: Form, fields: list[str], ask_station: bool) -> Question[Values]:
    crops, look = form.prep["crops"], form.prep["looks"]["second"]
    whole = ask_station or set(fields) - set(crops)
    pictures = [("The whole page:", storage.get(form.prep["original"]))] if whole else []
    pictures += [(f"Close-up of the row {f}:", images.look(storage.get(crops[f]), look)) for f in fields if f in crops]

    def parse(data: dict[str, Any]) -> Values:
        out = prompts.read_boxes({f: v for f, v in data.items() if f != "station"}, fields)
        if ask_station:
            code = "".join(ch for ch in str(data.get("station") or "") if ch in "0123456789")
            out["station"] = Value(code, None, "written") if len(code) == 15 else NOT_READ
        return out

    names = [*fields, *(["station"] if ask_station else [])]
    return Question(prompts.look_again(form.form_type, form.names, fields, ask_station), pictures,
                    prompts.shape({f: prompts.text() for f in names}), parse, "marked", look)


def save_look(c: Conn, form: Form, task: Row, seen: Values) -> None:
    counted = {r["field"]: Value(r["as_written"], r["value"], r["mark"]).says for r in
               c.execute("SELECT field, as_written, value, mark FROM field_results WHERE version_id = %s", (form.version_id,))}
    differs = any(v.as_written != form.station_code if f == "station" else v.says != counted.get(f)
                  for f, v in seen.items())
    c.execute(
        """UPDATE tasks SET ai_recheck = %s, ai_look = %s, priority = CASE WHEN %s THEN least(priority, 1) ELSE priority END
           WHERE id = %s AND state IN ('open', 'reviewer')""",
        (Jsonb({f: {"as_written": v.as_written, "value": v.value, "mark": v.mark} for f, v in seen.items()}) if seen else None,
         "done" if seen else "gave_up", differs, task["id"]),
    )
