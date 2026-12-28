"""What we show a model for each kind of question."""
from typing import Any

from app import storage
from app.workers import images, prompts
from app.workers.form import Form
from app.workers.openrouter import PermanentError
from app.workers.reading import Question, Values
from app.workers.station_table import ROWS


def boxes_question(form: Form, prompt: str, pictures: list[tuple[str, bytes]], picture: str, look: str, view: str = "table",
                   ) -> Question[Values]:
    def parse(answer: dict[str, Any]) -> Values:
        seen = prompts.read_boxes(answer, form.fields)
        written = set(form.names) - set(form.prep["empty_boxes"]) if form.prep["gate"] else set()
        honest = ("written", "unreadable") if form.prep.get("cut_off") else ("written",)
        if written and all(seen[f].mark not in honest for f in form.names):  # seen on real scans, from one host
            raise PermanentError("the answer says all votes are empty, but there is writing")
        return seen

    return Question(prompt, pictures, prompts.shape({f: prompts.text() for f in form.fields}), parse, picture, look, view)


def prepared(form: Form, name: str) -> bytes:
    return images.look(storage.get(form.prep["table"]), form.prep["looks"][name])


def table_question(form: Form) -> Question[Values]:
    """The prepared close-up of the number tables."""
    return boxes_question(form, prompts.whole(form.form_type, form.names, form.fields, form.office),
                          [("", prepared(form, "first_1"))], "prepared", form.prep["looks"]["first_1"])


def rows_question(form: Form) -> Question[Values]:
    """One prepared picture for each row, so that a number cannot be moved to the neighbouring candidate."""
    crops, look = form.prep["crops"], form.prep["looks"]["first_2"]
    if set(form.fields) - set(crops) or not form.prep.get("rows_fit", True):
        return table_question(form)
    return boxes_question(form, prompts.rows(form.form_type, form.names, form.fields),
                          [(f"Row {f}:", images.look(storage.get(crops[f]), look)) for f in form.fields], "prepared", look, "rows")


def original_question(form: Form) -> Question[Values]:
    """The page as published, only turned upright and shrunk."""
    return boxes_question(form, prompts.whole(form.form_type, form.names, form.fields, form.office),
                          [("", storage.get(form.prep["original"]))], "original", "none")


def beside(key: str) -> str:
    """Where the normalized copy of a stored picture is."""
    return key.removesuffix(".jpg") + "-normalized.jpg"


def normalize(form: Form, tables: list[str]) -> bool:
    """Make the normalized copies. False when the form has no close-up of its tables, or it cannot be opened."""
    try:
        for key in tables:
            storage.put(beside(key), images.normalized(storage.get(key)), "image/jpeg")
    except images.BadImage:
        return False
    return bool(tables)


def in_two_ways(key: str) -> list[tuple[str, bytes]]:
    return [("In colour:", storage.get(key)), ("The same picture, normalized so that faint writing is darker:", storage.get(beside(key)))]


def normalized_question(form: Form) -> Question[Values]:
    """The close-up of the number tables in colour and normalized. Only colour shows different inks."""
    return boxes_question(form, prompts.TWO_WAYS + prompts.whole(form.form_type, form.names, form.fields, form.office),
                          in_two_ways(form.prep["table"]), "normalized", "normalized-1")


def both_question(form: Form) -> Question[Values]:
    """The original and the prepared picture together. No close-ups of single numbers: some were cut from the wrong place."""
    pictures = [("The original page:", storage.get(form.prep["original"]))]
    if form.prep["table"]:
        pictures.append(("The same form, prepared: a close-up of its number tables:", prepared(form, "second")))
    return boxes_question(form, prompts.BOTH + prompts.whole(form.form_type, form.names, form.fields, form.office),
                          pictures, "both", form.prep["looks"]["second"])


def station_table_question(form: Form, picture: str, name: str, part: int | None = None) -> Question[prompts.Table]:
    """The printed table of a B form, or one `part` of a long one."""
    prep, look = form.prep, form.prep["looks"][name]
    shown = [("", storage.get(prep["original"]))] if picture in ("original", "both") else []
    table = prep["table"] if part is None else prep["tables"][part]
    if picture == "normalized":
        shown, look = in_two_ways(table), "normalized-1"
    elif picture != "original" and table:
        shown.append(("The same form, prepared: its station table:" if picture == "both" else "", images.look(storage.get(table), look)))
    ends = part is None or part == len(prep["tables"]) - 1
    longest = 14000 if part is None else (ROWS + 1) * (60 + 6 * (len(form.names) + 3))
    return Question((prompts.TWO_WAYS if picture == "normalized" else "") + prompts.station_table(form.form_type, form.names, part is not None, ends), shown, prompts.station_table_shape(ends),
                    lambda d: prompts.read_table(d, form.names, ends, part is not None), picture, look, think=False, max_tokens=longest, part=part)


def parts(form: Form) -> list[int]:
    """The parts of a station table too long for one question."""
    return list(range(len(form.prep.get("tables") or ())))
