"""Who leads and every candidate's votes, as the server writes them. web/js/lead.js draws the same: tests/test_pages.py compares."""
from html import escape

from app.called import first_and_last, short_name
from app.db import Row
from app.words import in_words, num, rounded, share, t


def ranked(candidates: list[Row]) -> list[Row]:
    """Most votes first, and in ballot order when they have the same. Without a number on any form `votes` is None, never 0,
    and they come last."""
    rows = [{**c, "votes": None if c["people_confirmed"] is None and c["ai_agreed"] is None else (c["people_confirmed"] or 0) + (c["ai_agreed"] or 0)}
            for c in candidates]
    return sorted(rows, key=lambda c: 1 if c["votes"] is None else -c["votes"])


def compared(rows: list[Row]) -> bool:
    """With a number of one candidate only, nobody knows a share or a lead."""
    return len(rows) == 1 or (len(rows) > 1 and rows[1]["votes"] is not None)


def everyone(rows: list[Row]) -> int:
    return sum(c["votes"] or 0 for c in rows)


def headline(rows: list[Row], forms: int) -> str:
    """Who leads and by how much, never who has won. web/js/lead.js says the same: tests/test_pages.py compares them."""
    if not forms:
        return t("lead.no_forms")
    if not rows or not rows[0]["votes"]:
        return t("lead.no_votes", n=forms)
    most = rows[0]["votes"]
    votes = t("lead.votes", n=most, text=num(most))
    if len(rows) == 1:
        return t("lead.only", name=short_name(rows[0], rows), votes=votes)
    if not compared(rows):
        return t("lead.alone", name=short_name(rows[0], rows), votes=votes)
    level = sum(c["votes"] == most for c in rows)
    if level == 2:
        return t("lead.tie", first=short_name(rows[0], rows), second=short_name(rows[1], rows), votes=votes)
    if level > 2:
        return t("lead.tie_more", n=level, votes=votes)
    gap = most - rows[1]["votes"]
    return t("lead.leads", name=short_name(rows[0], rows), gap=t("lead.votes", n=gap, text=in_words(gap)))


def two(rows: list[Row]) -> str:
    """The first two with their votes in large digits. In a tie the headline has the number."""
    if len(rows) < 2 or not rows[0]["votes"] or rows[0]["votes"] == rows[1]["votes"]:
        return ""
    totals = [("–", "") if c["votes"] is None else rounded(c["votes"]) for c in rows[:2]]
    if totals[0] == totals[1]:  # the headline names a lead, so the numbers must show it
        totals = [(num(c["votes"]), "") for c in rows[:2]]
    small = {k: f"<small>{escape(t(f'number.{k}_only'))}</small>" for k in ("about", "million")}
    items = "".join(
        f'<li><span class="who">{escape(first_and_last(c, rows))}</span> <span class="big">{small["about"] + " " if kind == "about" else ""}'
        f'<b>{digits}</b>{" " + small["million"] if kind == "million" else ""}</span> '
        f'<b class="share-of">{escape(_no_number(c) if c["votes"] is None else _share_of(c, rows))}</b></li>'
        for c, (digits, kind) in zip(rows, totals, strict=False))
    return f'<ol class="two{" long" if any(len(d) > 5 for d, _ in totals) else ""}">{items}</ol>' + (
        _line([rows[0]["votes"], rows[1]["votes"], everyone(rows[2:])]) if compared(rows) else "")


def _line(parts: list[int]) -> str:
    """The first, the second and everyone else in one thin line, with a gap between."""
    parts = [n for n in parts if n]
    x, room, drawn = 0.0, 1000 - 5 * (len(parts) - 1), ""
    widths = [max(4, room * n / sum(parts)) for n in parts]  # a few votes can still be seen, as in web/css/results.css
    for wide in (w * room / sum(widths) for w in widths):
        drawn += f'<rect x="{x:.1f}" width="{wide:.1f}" height="1"/>'
        x += wide + 5
    return f'<svg class="line" viewBox="0 0 1000 1" preserveAspectRatio="none" aria-hidden="true">{drawn}</svg>'


def candidates(result: Row, file: str) -> str:
    """`file` is the address of all the numbers."""
    rows = ranked(result["candidates"])
    if not rows:
        return ""
    counted = bool(rows[0]["votes"])
    body = "".join(
        f'<tr><th scope="row">{escape(c["name"])}{_soft(c["party"])}{_soft(_no_number(c)) if counted else ""}</th> ' + (f'<td><b>{"–" if c["votes"] is None else num(c["votes"])}</b></td> <td>{escape(_share_of(c, rows))}</td>' if counted else "") + "</tr>"
        for c in rows)
    top = (f'<thead><tr><th scope="col">{escape(t("home.candidate"))}</th><th scope="col">{escape(t("home.votes"))}</th><th scope="col">{escape(t("home.share"))}</th></tr></thead>'
           if counted else "")
    foot = f'<tfoot><tr><th scope="row">{escape(t("home.valid"))}</th> <td><b>{num(everyone(rows))}</b></td><td></td></tr></tfoot>' if counted else ""
    link = f'<a class="tap" href="{escape(file)}">{escape(t("home.file"))}</a>' if counted else ""
    return f'<div class="heading"><h2>{escape(t("home.candidates"))}</h2></div><table>{top}<tbody>{body}</tbody>{foot}</table>{link}'


def _share_of(c: Row, rows: list[Row]) -> str:
    return "" if c["votes"] is None or not compared(rows) else share(c["votes"], everyone(rows))


def _no_number(c: Row) -> str:
    """The sum leaves out forms where this candidate has no number: say so beside it."""
    n = c.get("stations_without_a_number")
    return t("home.no_number", n=n) if n else ""


def _soft(text: str | None) -> str:
    return f' <span class="soft">{escape(text)}</span>' if text else ""
