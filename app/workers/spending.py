"""The limits on what AI may cost. The most a call can cost is set aside before it is made."""
from collections.abc import Iterable
from decimal import Decimal

from psycopg.types.json import Jsonb

from app.config import settings
from app.db import Conn, tx
from app.workers import openrouter
from app.workers.form import Form
from app.workers.openrouter import Model, Paused, PermanentError, TryAgain, Usage
from app.workers.steps import NotNow, setting, why_paused

REMARKS_SHARE = 0.5  # of the money for a day: once half is spent, on anything, the rest is only for votes


# When an admin asks for a form to be tallied again, it may cost as much as a new one: what it cost before no longer counts.
SINCE = """at > coalesce((SELECT max(l.at) FROM audit_log l WHERE l.detail->>'version_id' = version_id
                          AND l.action = 'form_retallied'), '-infinity')"""


class NoAnswers(TryAgain):
    """Calls to this model got no answer. What they may have cost leaves no room for another one now."""


def limit(form: Form) -> float:
    """What one form may cost. The table of a B or C form is many times longer than a polling station form."""
    return settings.ai_table_limit_usd if form.form_type.endswith(("B", "C")) else settings.ai_form_limit_usd


def reserve(form: Form, step: str, model: Model, usd: float) -> int:
    """Set aside the most a call can cost, before it is made. One at a time, so that calls made together cannot pass a
    limit between them. If we never learn the real cost, this stays as the cost."""
    with tx() as c:
        today = _today(c)
        waiting = why_paused(c)
        if waiting:
            raise NotNow(waiting, openrouter.FREE)
        most, remarks = float(setting(c, "ai_daily_limit_usd", 25)), step == "remarks"
        if remarks and today + usd > most * REMARKS_SHARE:
            raise NotNow("the money left today is for votes", openrouter.FREE)
        if today + usd > most:
            raise Paused("today's spending limit is reached", openrouter.FREE)
        spent = c.execute(  # one call without an answer does not hold up the form, nor do those of another model
            f"""SELECT coalesce(sum(usd) FILTER (WHERE billed_to <> 'unknown'), 0) AS form, coalesce(sum(usd) FILTER (WHERE lost)
                 - max(usd) FILTER (WHERE lost), 0) AS unsure FROM (SELECT usd, billed_to, billed_to = 'unknown'
                 AND model = %s AND at > now() - interval '1 hour' AS lost FROM costs WHERE version_id = %s
                 AND (%s OR pass <> 'remarks') AND {SINCE}) x""",  # what the remarks cost never keeps a vote from being read
            (model.name, form.version_id, remarks)).fetchone()
        assert spent
        left = limit(form) - usd - float(spent["form"])
        if left < 0 or _hangs(c, form, model, remarks):
            raise PermanentError("this form's spending limit is reached", openrouter.FREE)
        if left < float(spent["unsure"]):  # calls without an answer: an outage is not the form's fault, so it waits
            raise NoAnswers("too many calls without an answer", openrouter.FREE)
        row = c.execute(
            """INSERT INTO costs (version_id, pass, model, usd, billed_to, ok) VALUES (%s, %s, %s, %s, 'unknown', false)
               RETURNING id, usd""", (form.version_id, step, model.name, usd)).fetchone()
        assert row
        _add(c, row["usd"])  # as saved, which is rounded: else the total drifts away from the sum of the costs
        return int(row["id"])


# The setting `ai_spent_today` is a running total, so that a call does not add up all of today's costs. Whoever holds its
# row is the only one setting money aside.
TODAY = "(now() AT TIME ZONE 'Africa/Nairobi')::date::text"


def _today(c: Conn) -> float:
    """Lock today's total and return it. The first call of a day adds it up from the costs."""
    c.execute("INSERT INTO settings (key, value) VALUES ('ai_spent_today', '{}') ON CONFLICT DO NOTHING")
    row = c.execute(f"""SELECT value, value->>'day' = {TODAY} AS right_day FROM settings
                        WHERE key = 'ai_spent_today' FOR NO KEY UPDATE""").fetchone()
    assert row
    if not row["right_day"]:
        row = c.execute(
            f"""UPDATE settings SET value = jsonb_build_object('day', {TODAY}, 'usd', (SELECT coalesce(sum(usd), 0) FROM costs
                  WHERE at >= date_trunc('day', now(), 'Africa/Nairobi'))) WHERE key = 'ai_spent_today' RETURNING value""").fetchone()
        assert row
    return float(row["value"]["usd"])


def _add(c: Conn, usd: Decimal) -> None:
    c.execute("""UPDATE settings SET value = jsonb_set(value, '{usd}', to_jsonb((value->>'usd')::numeric + %s::numeric))
                 WHERE key = 'ai_spent_today'""", (usd,))


def _hangs(c: Conn, form: Form, model: Model, remarks: bool) -> bool:
    """Several calls for this form got no answer while the same model did answer about other forms."""
    row = c.execute(
        f"""SELECT count(*) AS n FROM costs u WHERE version_id = %s AND model = %s AND billed_to = 'unknown' AND {SINCE}
             AND (%s OR pass <> 'remarks') AND EXISTS (
             SELECT 1 FROM costs o WHERE o.model = u.model AND o.version_id <> u.version_id AND o.ok
             AND (%s OR o.pass <> 'remarks')
             AND o.at BETWEEN u.at - interval '10 minutes' AND u.at + interval '10 minutes')""",
        (form.version_id, model.name, remarks, remarks)).fetchone()
    return bool(row and row["n"] >= 3)


def paid(cost_id: int, usage: Usage | None, ok: bool = False) -> None:
    """Replace what was set aside with the real cost. When nobody told us the cost, the amount set aside stands."""
    if usage is None:
        return
    with tx() as c:
        _today(c)
        before = c.execute("""SELECT usd, at >= date_trunc('day', now(), 'Africa/Nairobi') AS today FROM costs WHERE id = %s
                              FOR UPDATE""", (cost_id,)).fetchone()
        now = c.execute("UPDATE costs SET tokens_in = %s, tokens_out = %s, usd = %s, billed_to = %s, ok = %s WHERE id = %s RETURNING usd",
                        (usage.tokens_in, usage.tokens_out, usage.usd, usage.billed_to, ok, cost_id)).fetchone()
        if before and now and before["today"]:
            _add(c, now["usd"] - before["usd"])


def never_asked(first: Iterable[Model], second: Iterable[Model]) -> list[str]:
    """Models that can never be asked, because the most one call can cost does not fit in what a form may cost. Saved for
    staff to see (app/health.py)."""
    found = []
    # The size of the pictures and the question, in letters, and the longest answer. A first round really costs up to 4 cents
    # for a station form, and 6 for a table.
    for name, most, letters, answer, before in (("AI_FORM_LIMIT_USD", settings.ai_form_limit_usd, 16_200, 8000, 0.04),
                                                ("AI_TABLE_LIMIT_USD", settings.ai_table_limit_usd, 23_000, 14_000, 0.06)):
        for paid_before, models in ((0.0, first), (before, second)):
            for m in models:
                usd = paid_before + openrouter.most(m, " " * letters, [], min(answer, m.longest) if answer == 8000 else answer)
                if usd > most:
                    found.append(f"{m.name} needs up to ${usd:.2f} for a form, more than {name} (${most:g})")
    with tx() as c:
        c.execute("""INSERT INTO settings (key, value) VALUES ('ai_never_asked', %s)
                     ON CONFLICT (key) DO UPDATE SET value = excluded.value""", (Jsonb(found),))
    return found
