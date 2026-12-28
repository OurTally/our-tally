"""Linking a file nobody could place to its station, by what is printed on it."""
import difflib
import re

from app.db import Row, tx
from app.linking import STATION_SLOT, check_election, link
from app.workers import images, ocr
from app.workers.form import Form, still
from app.workers.images import Image
from app.workers.ocr import Word


def printed_codes(image: Image, words: list[Word]) -> dict[str, str]:
    return {"qr": ocr.qr(image), "code": ocr.station_code(image, words)}


def match_station(form: Form, image: Image) -> bool:
    """Link a file nobody could place to its station, by the code printed on it. Only an exact match in the register of
    an open election counts. OCR sometimes misreads a digit into another real station's code, so without the QR code the
    printed name and "1 of 2" must match too."""
    image = images.straighten(image)
    words = ocr.words(image)
    codes = printed_codes(image, words)
    text = " ".join(w.text for w in words)
    if re.fullmatch(r"[0-9]{15}3[4-9]", codes["qr"]):
        code, form_type, sure = codes["qr"][:15], codes["qr"][15:] + "A", True
    else:
        kind = re.search(r"FORM\s*(3[4-9])\s*A\b", text)
        code, form_type, sure = codes["code"], (kind[1] + "A" if kind else ""), False
    if not code or not form_type:
        return False
    with tx() as c:
        if still(c, form) is None:
            return False
        # A file sent for one election is never looked up in another.
        found = [(e["id"], slot) for e in c.execute(
                     """SELECT id FROM elections WHERE status = 'open' AND id = coalesce((SELECT detail->>'election_id' FROM audit_log
                        WHERE detail->>'version_id' = %s AND action = 'file_received' LIMIT 1), id)""", (form.version_id,)).fetchall()
                 for slot in c.execute(STATION_SLOT, {"e": e["id"], "code": code, "a_form": form_type}).fetchall()]
        if len(found) != 1:
            return False
        election_id, slot = found[0]
        if not check_election(c, election_id):  # locked before the form, as everywhere
            return False
        station = c.execute("""SELECT centre_name, stream, (SELECT count(*) FROM stations o WHERE o.election_id = s.election_id
              AND o.ward_id = s.ward_id AND o.centre_code = s.centre_code) AS streams FROM stations s WHERE id = %s""",
                            (slot["station_id"],)).fetchone()
        if not sure and not (station and named(image, words, station)):
            return False
        seen = c.execute("SELECT max(fetched_at) AS at FROM sightings WHERE version_id = %s", (form.version_id,)).fetchone()
        at = seen["at"] if seen and seen["at"] else form.fetched_at
        link(c, form.version_id, election_id, {**slot, "form_type": form_type}, at)
    return True


def named(image: Image, words: list[Word], station: Row) -> bool:
    """Does the line "Name of Polling Station" hold exactly this name, and this stream of as many as the register has?"""
    h, w = image.shape[:2]
    label = min((x for x in words if x.y < h * 0.35 and x.x < w * 0.3 and ocr.near(x.text, "station")), key=lambda x: x.y, default=None)
    if label is None:
        return False
    line = sorted((x for x in words if x.x > label.x + label.w and abs(x.y - label.y) < 1.2 * label.h), key=lambda x: x.x)
    text = re.fullmatch(r"(.+?)\s*POLLING\s*STATION\s*(\d+)\s*of\s*(\d+)\b.*", " ".join(x.text for x in line), re.IGNORECASE)
    if not text or (int(text[2]), int(text[3])) != (station["stream"], station["streams"]):
        return False
    ours, seen = (re.sub(r"[^a-z0-9]", "", name.lower()) for name in (station["centre_name"], text[1]))
    parts = re.findall(r"[a-z]{4,}", station["centre_name"].lower())
    return difflib.SequenceMatcher(None, ours, seen).ratio() >= 0.9 and all(
        any(ocr.near(x.text, p) for x in line) or p in seen for p in parts)
