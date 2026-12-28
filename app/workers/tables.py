"""From the saved readings of a ward or constituency form to its table and the comparison with our station forms."""
from psycopg import Rollback

from app import derived
from app.checks import Value
from app.db import tx
from app.settling.filling import fill_all
from app.workers import prompts
from app.workers.agreeing import pairs, saved_readings
from app.workers.form import Form, flag, still
from app.workers.questions import parts


def _number(v: Value) -> int | str:
    """A printed "-" and a printed 0 are the same number. Blank is never zero."""
    return 0 if v.mark == "dash_only" else v.mark if v.value is None else v.value


def same_table(a: prompts.Table, b: prompts.Table) -> prompts.Table | None:
    """The table two models agree on, or None. A cell that neither could read stays unreadable, and a dash is kept."""
    if [code for code, _ in a] != [code for code, _ in b]:
        return None
    if any(_number(x[f]) != _number(y[f]) for (_, x), (_, y) in zip(a, b, strict=True) for f in x):
        return None
    return [(code, {f: y[f] if y[f].mark == "dash_only" else x[f] for f in x}) for (code, x), (_, y) in zip(a, b, strict=True)]


def unread(t: prompts.Table) -> int:
    return sum(v.mark == "unreadable" for _, cells in t for v in cells.values())


def contradict(a: prompts.Table, b: prompts.Table) -> bool:
    """A cell that one of them could not read says nothing against the other."""
    return [code for code, _ in a] != [code for code, _ in b] or any(
        _number(x[f]) != _number(y[f]) and "unreadable" not in (x[f].mark, y[f].mark)
        for (_, x), (_, y) in zip(a, b, strict=True) for f in x)


def agreed_parts(form: Form) -> list[prompts.Table | None]:
    """What two models agree on for each part of the table, which is mostly one part. None where they do not."""
    readings = saved_readings(form, lambda d: prompts.read_table(d, form.names, "total" in d, bool(parts(form))))
    out: list[prompts.Table | None] = []
    for part in parts(form) or [0]:
        same = pairs(form, [r for r in readings if r.part == part])
        agreed = sorted((t for a, b in same if (t := same_table(a.seen, b.seen))), key=unread)
        out.append(agreed[0] if agreed and not any(contradict(agreed[0], t) for t in agreed) else None)
    return out


def open_parts(form: Form) -> list[int]:
    """The parts of a long table to read again: those without agreement, or all when the table as a whole does not add up."""
    found = agreed_parts(form)
    return [i for i, t in enumerate(found) if t is None] or list(range(len(found)))


def settle_table(form: Form, last: bool = False) -> bool:
    """Save the table of a B form when two models agree on all of it, and compare it with our station forms. When it does
    not add up or has a cell nobody could read, it is read again first. After the `last` reading it is saved as it is,
    with flags: a fault on the paper is what the public most needs to see. True: nothing more to do."""
    found = agreed_parts(form)
    if None in found:
        return False
    table, settled = [row for part in found for row in part or ()], False
    with tx() as c:
        if still(c, form) is None:
            return True
        with c.transaction():
            # When preprocess did not see the end of the table, a page of it may be lost. Only right sums prove that none is.
            if derived.store_rows(c, form.version_id, table) and (not last or form.prep.get("end_unseen")):
                raise Rollback
            if form.prep.get("pages", 1) > form.prep.get("pages_read", 1):  # store_rows writes the flags afresh
                flag(c, form.version_id, "several_pages")
            derived.compare_form(c, form.version_id)
            settled = True
    if settled:
        fill_all(form.version_id)
    return settled
