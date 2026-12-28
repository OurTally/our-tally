"""Queue 1, ordinary computing: set the page upright and straight, cut out the number tables, and read the print."""
import logging
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from botocore.exceptions import ClientError
from psycopg.types.json import Jsonb

from app import settle, storage
from app.config import settings
from app.db import Row, tx
from app.jobs import RETRY, enqueue, queue
from app.workers import border, cuts, form_2017, images, ink, lines, ocr, prompts, station_table
from app.workers.form import Form, flag, load, still
from app.workers.images import BadImage, Image
from app.workers.layout import Layout, find_tables
from app.workers.ocr import Word
from app.workers.openrouter import CallFailed, Paused, PermanentError
from app.workers.reading import FIRST, Question, ask
from app.workers.steps import NotNow, pause
from app.workers.which_station import match_station, printed_codes

log = logging.getLogger("ourtally.workers")
MOST_PAGES = 10  # of the station table of a ward or constituency form
SEVERAL = "the picture shows more than one form"
REFERENCE = "references/34A-2017.jpg"  # a photo, so it is kept in storage and never in git


@dataclass
class Page:
    image: Image
    words: list[Word]
    original: Image | None = None  # only turned upright and straightened, where `image` is more than that
    layout: Layout | None = None  # station forms
    table: tuple[int, int, int, int] | None = None
    stations: station_table.Table | None = None  # ward and constituency forms
    why: str = ""  # why the gate failed; empty when it passed
    codes: dict[str, str] = field(default_factory=dict)


@queue.task(name="preprocess", queue="preprocess", retry=RETRY)
def preprocess(version_id: str, generation: int) -> None:
    form = load(version_id, generation, ["received"])
    if form is None:
        return
    try:
        data = storage.get(form.storage_key)
        image, pages = images.open_page(data, form.media_type)
        if not form.form_type:
            if not match_station(form, image):
                with tx() as c:
                    if still(c, form):
                        settle.open_task(c, version_id, "station", "station", "doubt", generation=generation)
                return
            matched = load(version_id, generation, ["received"])
            if matched is None:
                return
            form = matched
        found = find_all(form, data, image, pages)
        prep = save(form, found[0], found[1:]) | {"pages": pages, "pages_read": len(found), "end_unseen": bool((end := found[-1].stations) and not end.total)}
    except BadImage as e:
        log.warning("%s has no usable picture: %s", version_id, e)
        with tx() as c:
            if still(c, form):
                c.execute("UPDATE form_versions SET failed_reason = %s WHERE id = %s", (str(e), version_id))
                settle.open_task(c, version_id, "whole_form", "whole_form", "doubt", generation=generation)
        return
    with tx() as c:
        if settle.advance(c, version_id, generation, "preprocessed"):
            c.execute("UPDATE form_versions SET prep = %s WHERE id = %s", (Jsonb(prep), version_id))
            if prep["cut_off"]:
                flag(c, version_id, "cut_off")
            if pages > len(found):
                flag(c, version_id, "several_pages")  # the others are not read
            enqueue(c, "first_pass", version_id, generation)


# Finding the tables ---------------------------------------------------------------------------------------------
def reference(form: Form) -> bytes | None:
    if form.form_type != "34A" or form.held_on != form_2017.ELECTION:
        return None
    try:
        return storage.get(REFERENCE)
    except ClientError as e:
        if e.response["ResponseMetadata"]["HTTPStatusCode"] != 404:
            raise
        return None


def turns(image: Image) -> Iterator[int]:
    """How far to turn the page, the likeliest first. Most files are upright, so OCR is only asked after that."""
    yield 0
    yield ocr.turned_by(image)
    yield from (180, 90, 270)


def find_all(form: Form, data: bytes, image: Image, pages: int) -> list[Page]:
    """The first page, and for a ward or constituency form every page up to the end of its station table."""
    found = [find(form, image)]
    if not form.form_type.endswith("A"):
        while (table := found[-1].stations) and not table.total and len(found) < min(pages, MOST_PAGES):
            found.append(find(form, images.open_page(data, form.media_type, len(found))[0]))
        if table is None and len(found) > 1:
            found.pop()  # likely the page after the table, whose totals OCR missed. `end_unseen`: see settle_table
        elif table and not table.total:
            found[-1].why = "the station table does not end with its totals"
    return found


def find(form: Form, image: Image) -> Page:
    """The upright, straight page with its tables. If they are not found, the page is still set upright and `why` is set."""
    known = reference(form)
    match = form_2017.match_reference(image, known) if known else None
    if known and match:
        flat, original, several = match
        words = ocr.words(flat, images.PHOTO)
        if several:
            return Page(original, words, why=SEVERAL, codes=printed_codes(flat, words))
        shift = form_2017.reference_shift(words, known)
        if shift:
            layout = form_2017.layout_2017(flat.shape, *shift)
            return Page(flat, words, original, layout, layout.table, codes=printed_codes(flat, words))
    seen: dict[int, list[Word]] = {}
    pages: dict[int, Image] = {}
    for turn in turns(image):
        if turn in seen:
            continue
        other = pages.get((turn + 180) % 360)  # a page lies as crooked upside down
        page = pages[turn] = images.straighten(images.turn(image, turn)) if other is None else images.turn(other, 180)
        seen[turn] = ocr.words(page)
        if found := with_tables(form, page, seen[turn]):
            return found
    turn = max(seen, key=lambda t: ocr.landmarks(seen[t]))
    if ocr.landmarks(seen[turn]) < 8:
        turn = ask_turn(form, image, turn)
    page = pages[turn]
    words = ocr.words(page, images.PHOTO)  # slower, for faint print
    return with_tables(form, page, words, True) or Page(page, words, why="the number tables were not found", codes=printed_codes(page, words))


def with_tables(form: Form, page: Image, words: list[Word], upright: bool = False) -> Page | None:
    """None when the tables are not there. `upright`: every way to turn the page was tried, and this is the best one. A picture of two forms has tables, but nobody can say which form they are of."""
    if form.form_type.endswith("A"):
        several = ocr.several_forms(words, form.names.values(), page.shape)
        layout = find_tables(page, words, form.names) if form.names and not several else None
        table = layout.table if layout else None
    else:
        tables = station_table.find_station_tables(page, len(form.names))
        if not tables and upright:  # on a page that lies sideways this would find tables that are not there
            straight = station_table.square(page)  # and without the pattern on the paper, whose lines look like rows
            if tables := station_table.find_station_tables(images.clean(straight), len(form.names)):
                page = straight
        several, layout, table = len(tables) > 1, None, tables[0].box if tables else None
    if several:
        return Page(page, words, why=SEVERAL, codes=printed_codes(page, words))
    return Page(page, words, None, layout, table, None if layout else tables[0], codes=printed_codes(page, words)) if table else None


def ask_turn(form: Form, image: Image, guess: int) -> int:
    """Ask a cheap model which way up the page is. The answer is saved, so a repeated job does not pay again. Any failure
    keeps our own guess."""
    if not settings.openrouter_api_key:  # normal: this worker opens untrusted files, so it has no key and no internet
        return guess

    def parse(data: dict[str, Any]) -> int:
        if data.get("turn") not in (0, 90, 180, 270):
            raise PermanentError("not a turn")
        return int(data["turn"])

    q = Question(prompts.TURN, [("", images.jpeg(image, 1000))], prompts.TURN_SHAPE, parse, "turn", "none", think=False, max_tokens=200)
    try:
        return ask(form, "ocr", FIRST[1], q)
    except CallFailed as e:
        if isinstance(e, Paused) and not isinstance(e, NotNow):
            pause(str(e))
        return guess


def printed_heading(page: Page) -> str:
    """The print above the number tables. The rest of the page is left out: it has the party agents' ID and phone numbers,
    which we never collect."""
    end = page.table[1] if page.table else page.image.shape[0] * 0.2
    return " ".join(w.text for w in page.words if w.y < end).replace("\0", "")[:5000]


# Saving -----------------------------------------------------------------------------------------------------------
def save(form: Form, page: Page, more: Sequence[Page] = ()) -> Row:
    """Store the pictures. Returns what goes in `form_versions.prep`."""
    folder = f"derived/{form.sha256}"

    def put(name: str, image: Image, long_side: int, quality: int = 88) -> str:
        storage.put(f"{folder}/{name}.jpg", images.jpeg(image, long_side, quality), "image/jpeg")
        return f"{folder}/{name}.jpg"

    crops: dict[str, str] = {}
    asks: dict[str, str] = {}
    boxes: dict[str, str] = {}
    empty: list[str] = []
    at_border: list[str] = []
    cut: list[str] = []
    crossed: dict[str, list[str]] = {}
    for block in page.layout.blocks if page.layout else ():
        seen = ink.look(page.image, block)
        empty += seen.empty
        at_border += border.ink_at_border(page.image, block)
        cut += block.fields if border.cut_off(page.image, block) else ()
        crossed |= lines.crossed_out(page.image, block)
        close_ups = cuts.close_ups(page.image, block, seen.shift)
        for f, picture in (close_ups if seen.left else cuts.row_pictures(page.image, block, seen.shift)).items():
            crops[f] = put(f"rows/{f}", picture, 1400, 80)
        for f, picture in cuts.one_number(page.image, block, seen).items():
            asks[f] = put(f"asks/{f}", picture, 1400, 85)
        for f, picture in cuts.whole_rows(page.image, block, seen).items():
            boxes[f] = put(f"boxes/{f}", picture, images.LONG_SIDE, 85)
    table = None
    if page.table:
        x0, y0, x1, y1 = page.table
        table = put("table", page.image[y0:y1, x0:x1], 1800 if page.layout else 2600, 92)
    # A long station table is shown in pieces, each with the headings above it.
    pieces = [np.vstack([p.image[a:b, p.stations.box[0]: p.stations.box[2]] for a, b in piece])
              for p in (page, *more) if p.stations for piece in p.stations.pieces()]
    tables = [put(f"table-{i}", picture, 2600, 92) for i, picture in enumerate(pieces)] if len(pieces) > 1 else []
    expected = form.station_code + form.form_type[:2]
    other = page.why == SEVERAL or bool(form.station_code and re.fullmatch(r"[0-9]{17}", page.codes["qr"]) and page.codes["qr"] != expected)
    whole = put("page", page.image, 2400)
    put("small", page.image if page.original is None else page.original, 1000, 70)  # what the form's page shows on a phone
    why = next((p.why for p in (page, *more) if p.why), "")
    out: dict[str, Any] = {
        "page": whole, "original": whole if page.original is None else put("original", page.original, 2400), "table": table,
        "crops": crops, "asks": asks, "boxes": boxes, "looks": images.LOOKS, "gate": not why, "why": why,
        "ocr": printed_heading(page), **page.codes, "other_station": other,
        "empty_boxes": empty, "ink_at_border": at_border, "cut_off": cut, "crossed_out": crossed, "tables": tables,
        "more_pages": [put(f"page-{i}", p.image, 2400) for i, p in enumerate(more, 2)],
    }  # fmt: skip
    return out
