"""What the server writes into the page of one form, and of a polling station whose form is not here yet."""
from html import escape

from app.addresses import Place
from app.db import Row
from app.pages import Head, where
from app.shown import COUNTS
from app.words import num, t

# The same words as in web/js/common.js.
STATUS = {"ai_agreed": "tallied", "people_confirmed": "tallied", "under_review": "review", "needs_people": "checking",
          "escalated": "checking", "not_usable": "unusable"}


def named(form: Row) -> str:
    return str((form["station"] or form["area"])["name"])


def form_head(form: Row, place: Place) -> Head:
    station = form["station"]
    kind = "stream" if station and station["streams"] > 1 else "title"
    more = {"n": station["stream"], "all": station["streams"]} if station else {}
    about = f"{station['name']}, {where(place.path[-1:])}" if station else where(place.path)
    return Head(t(f"search.form.{kind}", type=form["form_type"], place=named(form), **more),
                t("search.form.about", office=t(f"search.office.{form['seat']}"), where=about), form["address"], t("search.share"))


def said(cell: Row) -> str:
    """A number as people should see it. A blank box is never shown as zero."""
    if cell["mark"] != "written":
        return t(f"mark.{cell['mark']}")
    return str(cell["as_written"]) if cell["value"] is None else num(cell["value"])


def _rows(rows: list[tuple[str, Row]]) -> str:
    return "".join(f'<li><span class="who">{escape(label)}</span><span class="{"number" if cell["mark"] == "written" else "words"}">'
                   f"{escape(said(cell))}</span></li>" for label, cell in rows)


def form_body(form: Row) -> str:
    station, usable = form["station"], form["votes_status"] != "not_usable"
    under = [t("form.title", type=form["form_type"], seat=t(f"office.{form['seat']}")),
             *([t("station.stream_of", n=station["stream"], all=station["streams"])] if station and station["streams"] > 1 else [])]
    state = (f'<p class="state"><span class="status">{escape(t("status." + STATUS.get(form["votes_status"], "waiting")))}</span></p>'
             if usable and not form["compared"] else f'<p>{escape(t("form.compared"))}</p>' if usable else f'<div class="message bad"><p>{escape(t("form.not_usable"))}</p></div>')
    totals = [(t("field.total"), form["total_valid_votes"]), *((t(f"field.{k}"), form["counts"][k]) for k in COUNTS)]
    if station and station["registered_voters"] and form["counts"]["registered"]["mark"] == "being_checked":  # nobody waits for it
        listed = {"mark": "written", "value": station["registered_voters"]}
        totals[1] = (t("field.registered_listed"), listed)
    numbers = "" if form["compared"] else (
        f'<section data-nosnippet><h2>{escape(t("field.votes_title"))}</h2><ul class="numbers">{_rows([(v["name"], v) for v in form["votes"]])}</ul>'
        f'<section class="totals panel"><h2>{escape(t("field.totals_title"))}</h2><ul class="numbers">{_rows(totals)}</ul></section>{_remarks(form["remarks"])}</section>')
    return (f'<div class="sides photo" data-server><div><h1>{escape(named(form))}</h1><p class="under-title">{escape(". ".join(under))}</p>{state}'
            f'<p><a href="{escape(form["image"]["url"])}">{escape(t("form.original"))}</a></p></div><div class="then">{numbers}</div></div>')


def _remarks(said: Row | None) -> str:
    """Words from a photo: they are shown as text and never as part of the page."""
    if not said:
        return ""
    text = said["text"] if said["mark"] == "written" else t("remarks.unreadable" if said["mark"] == "unreadable" else "remarks.none")
    by = "" if said["mark"] == "unreadable" else f'<p class="soft">{escape(t("remarks.by_ai"))}</p>'
    return f'<h2>{escape(t("remarks.title"))}</h2><p class="remarks">{escape(text)}</p>{by}'


def station_head(station: Row, address: str) -> Head:
    ward = station["ward"]["name"]
    return Head(t("search.station.title", place=station["name"], ward=ward),
                t("search.station.about", where=f"{station['name']}, {t('search.ward', name=ward)}, {t('search.county', name=station['county']['name'])}"),
                address, t("search.share"))


def station_body(station: Row, office: str | None) -> str:
    """Every form this stream should have, or only the one for `office`."""
    where_ = ([t("station.stream_of", n=station["stream"], all=station["streams"])] if station["streams"] > 1 else []) + [
        t("find.in", ward=station["ward"]["name"], county=station["county"]["name"])]
    rows = "".join(
        f'<li><a href="{escape(f["address"])}"><b>{name}</b> <span class="status">{escape(t("status." + STATUS.get(f["votes_status"], "waiting")))}</span></a></li>'
        if f["id"] else f'<li class="row"><b>{name}</b> <span>{escape(t("status.missing"))}</span></li>'
        for f in station["forms"] if office in (None, f["seat"]) for name in [escape(t(f"office.{f['seat']}"))])
    return (f'<div data-server><h1>{escape(station["name"])}</h1><p>{escape(". ".join(where_))}</p>'
            f'<p class="soft">{escape(t("station.voters", n=station["registered_voters"]))}</p><ul class="rows">{rows}</ul></div>')
