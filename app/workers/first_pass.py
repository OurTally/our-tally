"""Queue 2: two cheap models read the form at the same time. Accept only if they agree and every check passes. If they do
not agree on the prepared pictures, a second job in this queue shows both of them the original, and a third one the tables
in colour and normalized. Only then a stronger model reads it, which costs many times more."""
from concurrent.futures import ThreadPoolExecutor

from procrastinate import JobContext

from app import settle
from app.db import tx
from app.jobs import RETRY, enqueue, queue
from app.settling.base import REGISTERED
from app.workers.agreeing import accept, paper_is_wrong, read_form, saved_readings, weigh
from app.workers.form import Form, load, note, still
from app.workers.openrouter import CallFailed, Paused, PermanentError
from app.workers.questions import (
    normalize,
    normalized_question,
    original_question,
    parts,
    rows_question,
    station_table_question,
    table_question,
)
from app.workers.reading import FIRST, Question, ask
from app.workers.steps import run_step, setting
from app.workers.tables import open_parts, settle_table


@queue.task(name="first_pass", queue="first_pass", retry=RETRY, pass_context=True)
def first_pass(context: JobContext, version_id: str, generation: int) -> None:
    run_step("first_pass", context, version_id, generation, step)


def step(version_id: str, generation: int) -> None:
    form = load(version_id, generation, ["preprocessed"])
    if form is None:
        return
    with tx() as c:
        may_use_original = setting(c, "read_original_on", True) is True
    original = not form.prep["gate"] or bool(form.prep.get("read_original"))
    picture = "normalized" if form.prep.get("read_normalized") else "original" if original else "prepared"
    if (may_use_original or picture != "original") and read(form, picture):
        return
    fixed = picture != "normalized" and (original or not may_use_original) and normalize(form, hard_tables(form))
    with tx() as c:
        if fixed:
            if still(c, form):
                note(c, form, read_normalized=True)
                enqueue(c, "first_pass", version_id, generation)
        elif original or not may_use_original:
            if settle.advance(c, version_id, generation, "escalated"):
                enqueue(c, "second_pass", version_id, generation, priority=10)  # before looks asked for by marks
        elif still(c, form):
            note(c, form, read_original=True)
            enqueue(c, "first_pass", version_id, generation)


def hard_tables(form: Form) -> list[str]:
    """The pictures that a normalized copy may help with. None when only the paper is wrong, or when two readings of it could
    not confirm each other (no gate)."""
    if not form.prep["gate"] or not form.prep["table"]:
        return []
    if form.form_type.endswith("A"):
        return [] if paper_is_wrong(form, saved_readings(form, read_form(form))) else [form.prep["table"]]
    return [form.prep["tables"][i] for i in open_parts(form)] if parts(form) else [form.prep["table"]]


def read(form: Form, picture: str) -> bool:
    """One step: both models, one kind of picture. True when the form needs no more reading."""
    if not form.form_type.endswith("A"):
        if long := parts(form):  # the original would be one long answer again
            for part in {"prepared": long, "normalized": open_parts(form)}.get(picture, []):
                ask_both(form, *(station_table_question(form, picture, name, part) for name in ("first_1", "first_2")))
            return settle_table(form)
        ask_both(form, station_table_question(form, picture, "first_1"), station_table_question(form, picture, "first_2"))
        return settle_table(form)
    if picture == "original":
        ask_both(form, original_question(form), original_question(form))
    elif picture == "normalized":
        ask_both(form, normalized_question(form), normalized_question(form))
    else:
        ask_both(form, table_question(form), rows_question(form))
    values, doubtful = weigh(form, saved_readings(form, read_form(form)))
    if doubtful - {REGISTERED}:
        return False
    accept(form, values, doubtful)
    return True


def ask_both[T](form: Form, one: Question[T], two: Question[T]) -> None:
    """Ask both models. The answers are saved, and one that cannot read this picture is passed over. When a model is busy
    the whole job is tried again, and the other model's saved answer is not bought twice."""
    with ThreadPoolExecutor(2) as pool:
        calls = [pool.submit(ask, form, "first_pass", model, q) for model, q in zip(FIRST, (one, two), strict=True)]
    errors = [e for call in calls if (e := call.exception()) and not isinstance(e, PermanentError)]
    for error in sorted(errors, key=lambda e: (isinstance(e, CallFailed), not isinstance(e, Paused))):
        raise error
