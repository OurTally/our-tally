"""Queue 2: two cheap models read the form at the same time. Accept only if they agree and every check passes. If they do
not agree on the prepared pictures, a second job in this queue shows both of them the original; then a stronger model
reads it."""
from concurrent.futures import ThreadPoolExecutor

from procrastinate import JobContext

from app import settle
from app.db import tx
from app.jobs import RETRY, enqueue, queue
from app.workers.agreeing import accept, read_form, saved_readings, weigh
from app.workers.form import Form, load, note, still
from app.workers.openrouter import CallFailed, Paused, PermanentError
from app.workers.questions import original_question, parts, rows_question, station_table_question, table_question
from app.workers.reading import FIRST, Question, ask
from app.workers.steps import run_step, setting
from app.workers.tables import settle_table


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
    if (may_use_original or not original) and read(form, original):
        return
    with tx() as c:
        if original or not may_use_original:
            if settle.advance(c, version_id, generation, "escalated"):
                enqueue(c, "second_pass", version_id, generation, priority=10)  # before looks asked for by marks
        elif still(c, form):
            note(c, form, read_original=True)
            enqueue(c, "first_pass", version_id, generation)


def read(form: Form, original: bool) -> bool:
    """One step: both models, one kind of picture. True when the form needs no more reading."""
    if not form.form_type.endswith("A"):
        if long := parts(form):  # the original would be one long answer again
            for part in long if not original else ():
                ask_both(form, *(station_table_question(form, "prepared", name, part) for name in ("first_1", "first_2")))
            return settle_table(form)
        picture = "original" if original else "prepared"
        ask_both(form, station_table_question(form, picture, "first_1"), station_table_question(form, picture, "first_2"))
        return settle_table(form)
    if original:
        ask_both(form, original_question(form), original_question(form))
    else:
        ask_both(form, table_question(form), rows_question(form))
    values, doubtful = weigh(form, saved_readings(form, read_form(form)))
    if doubtful:
        return False
    accept(form, values, ())
    return True


def ask_both[T](form: Form, one: Question[T], two: Question[T]) -> None:
    """Ask both models. The answers are saved, and one that cannot read this picture is passed over. When a model is busy
    the whole job is tried again, and the other model's saved answer is not bought twice."""
    with ThreadPoolExecutor(2) as pool:
        calls = [pool.submit(ask, form, "first_pass", model, q) for model, q in zip(FIRST, (one, two), strict=True)]
    errors = [e for call in calls if (e := call.exception()) and not isinstance(e, PermanentError)]
    for error in sorted(errors, key=lambda e: (isinstance(e, CallFailed), not isinstance(e, Paused))):
        raise error
