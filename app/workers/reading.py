"""Asking a model once: its answer is saved and never bought twice."""
import hashlib
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from psycopg.types.json import Jsonb

from app.checks import Value
from app.config import settings
from app.db import Conn, Row, tx
from app.workers import openrouter, pace
from app.workers.form import Form
from app.workers.openrouter import CallFailed, Model, PermanentError, TryAgain, Unusable, chosen
from app.workers.spending import paid, reserve

log = logging.getLogger("ourtally.workers")

FIRST, SECOND = chosen(settings.first_pass_models, settings.second_pass_models)
Values = dict[str, Value]


@dataclass(frozen=True)
class Question[T]:
    prompt: str
    pictures: list[tuple[str, bytes]]
    shape: dict[str, Any]
    parse: Callable[[dict[str, Any]], T]  # raises PermanentError when the shape is wrong
    picture: str  # which picture it shows: prepared, original, normalized, both, or marked (a second look after a report)
    look: str  # the treatment of the prepared picture, see images.LOOKS
    view: str = "table"  # or rows: one picture for each row
    think: bool = True
    max_tokens: int = 8000
    part: int | None = None  # which picture of a station table that is too long for one question


def ask[T](form: Form, step: str, model: Model, q: Question[T], last: bool = False) -> T:
    """Ask once and save the reading, or reuse the saved one. An answer we cannot use is saved too, so it is never bought
    again. Every attempt is recorded in `costs`."""
    asked = json.dumps([q.prompt, q.shape, q.think, [caption for caption, _ in q.pictures]], sort_keys=True)
    prompt_sha = hashlib.sha256(asked.encode()).hexdigest()
    images_sha = hashlib.sha256(b"".join(hashlib.sha256(jpeg).digest() for _, jpeg in q.pictures)).hexdigest()
    key = (form.version_id, form.generation, step, model.name, prompt_sha, images_sha)
    with tx() as c:
        saved = c.execute("""SELECT raw FROM readings WHERE version_id = %s AND generation = %s AND pass = %s AND model = %s
                             AND prompt_sha = %s AND images_sha = %s""", key).fetchone()
    if saved and saved["raw"].get("unusable"):
        raise PermanentError(f"{model.name} could not read this picture", openrouter.FREE)
    if saved:
        return q.parse(saved["raw"]["answer"])
    longest = min(q.max_tokens, model.longest) if q.think else q.max_tokens
    pictures = [jpeg for _, jpeg in q.pictures]
    sent_at = pace.take(step, form.version_id, model.name, openrouter.tokens(q.prompt, pictures) + longest)  # before money is set aside
    cost_id = reserve(form, step, model, openrouter.most(model, q.prompt, pictures, longest))
    seen = {"picture": q.picture, "look": q.look, "view": q.view} | ({} if q.part is None else {"part": q.part})
    try:
        reply = openrouter.call(model, q.prompt, q.pictures, q.shape, think=q.think, max_tokens=longest, stream=q.part is not None)
        raw = seen | {"model": reply.model, "answer": reply.data}
        try:
            answer = q.parse(reply.data)
        except PermanentError as e:
            raise Unusable(str(e), reply.usage, reply.data, reply.provider) from e
    except Unusable as e:
        log.warning("%s could not read %s: %s", model.name, form.version_id, e)
        paid(cost_id, e.usage)
        with tx() as c:
            _save(c, key, e.provider, seen | {"unusable": True, "answer": e.answer}, {})
        raise
    except CallFailed as e:
        log.warning("%s was not asked about %s: %s", model.name, form.version_id, e)
        paid(cost_id, e.usage)
        if isinstance(e, TryAgain) and e.code:
            pace.slow_down(model.name, form.version_id, sent_at, e)
        if q.part is None or e.usage is not None or not isinstance(e, TryAgain):
            raise
        # It broke off and may be charged. A long answer is asked for once more, and then never again by itself.
        if not last:
            return ask(form, step, model, q, last=True)
        with tx() as c:
            _save(c, key, None, seen | {"unusable": True, "answer": None, "why": str(e)}, {})
        raise PermanentError(f"{model.name}: the reply broke off twice", openrouter.FREE) from e
    with tx() as c:
        _save(c, key, reply.provider, raw, answer if isinstance(answer, dict) else {})
    paid(cost_id, reply.usage, ok=True)
    return answer


def _save(c: Conn, key: tuple[Any, ...], provider: str | None, raw: Row, values: Values) -> None:
    new = c.execute(
        """INSERT INTO readings (version_id, generation, pass, model, prompt_sha, images_sha, provider, raw)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING id""",
        (*key, provider, Jsonb(json.loads(json.dumps(raw).replace("\\u0000", "")))),
    ).fetchone()
    for field, v in values.items() if new else ():
        c.execute("INSERT INTO reading_values (reading_id, field, as_written, value, mark) VALUES (%s, %s, %s, %s, %s)",
                  (new["id"] if new else None, field, v.as_written.replace("\0", ""), v.value, v.mark))
