"""What the server writes into the pages about parties. web/js/parties.js draws the same with the newest numbers."""
from datetime import date
from html import escape

from app import addresses, pages
from app.db import Row
from app.words import num, share, t


def full_name(p: Row) -> str:
    """ "United Democratic Alliance (UDA)"."""
    if not p["name"]:
        return t("party.independent")
    return f"{p['name']} ({p['short']})" if p["short"] not in (None, p["name"]) else str(p["name"])


def steps(election: Row, p: Row | None = None) -> pages.Steps:
    first, all_of_them = (f"/{election['slug']}", str(election["name"])), t("party.title")
    return [first, (f"/{election['slug']}/parties", all_of_them), ("", p["short"] or full_name(p))] if p else [first, ("", all_of_them)]


def _whole(election: Row, p: Row | None, body: str) -> str:
    return f"<div data-server>{pages.trail(steps(election, p))}{body}</div>"


def _symbol(p: Row) -> str:
    return f'<img class="symbol" src="/web/parties/{escape(p["symbol"])}" alt="" width="28" height="28" loading="lazy">' if p["symbol"] else ""


def _row(tag: str, cells: list[str]) -> str:
    return "<tr>" + "".join(f'<{tag} scope="col">{escape(c)}</{tag}>' for c in cells) + "</tr>"


def everyone(election: Row, found: Row) -> str:
    """All parties, seat by seat. A seat without any votes has no leader yet, which is not 0."""
    seats = [o for o in found["offices"] if o["office"] != "president"]
    what = "led" if any(o["voted"] for o in seats) else "candidates"

    def cell(p: Row, o: Row) -> str:
        n = p["seats"].get(o["office"], {}).get(what, 0)
        said = f"<b>{num(n)}</b>" if n else "–" if what == "led" and not o["voted"] else "0"
        return f'<td data-seat="{escape(t(f"party.seat.{o["office"]}"))}">{said}</td>'

    def line(p: Row) -> str:
        colour = f'<svg class="swatch" viewBox="0 0 1 1" preserveAspectRatio="none" aria-hidden="true"><rect width="1" height="1" fill="{escape(p["colour"] or "#8c8c8c")}"/></svg>'
        link = f'<a href="/{election["slug"]}/parties/{escape(p["slug"])}">{escape(full_name(p))}</a>'
        return f'<tr><th scope="row"><span class="party">{colour}{_symbol(p)}{link}</span></th>{"".join(cell(p, o) for o in seats)}</tr>'

    voted = f'<p class="soft">{escape(t("party.voted", n=sum(o["voted"] for o in seats), all=sum(o["races"] for o in seats)))}</p>' if what == "led" else ""
    top = _row("th", [t("party.party"), *(t(f"party.seat.{o['office']}") for o in seats)])
    return _whole(election, None, f'<h1>{escape(t("party.title"))}</h1><p>{escape(t(f"party.shows_{what}"))}</p><div data-nosnippet>{voted}'
                  f'<table class="by-seat"><thead>{top}</thead><tbody>{"".join(line(p) for p in found["parties"])}</tbody></table></div>')


def one(election: Row, found: Row) -> str:
    p = found["party"]
    return _whole(election, p, f"<h1>{_symbol(p)}{escape(full_name(p))}</h1><div data-nosnippet>{_seats(election, found)}</div>"
                  f"{_about(p, found['facts'])}<div data-nosnippet>{_regions(election, found)}</div>")


def _seats(election: Row, found: Row) -> str:
    seats, some = found["party"]["seats"], any(o["voted"] for o in found["offices"])
    body = ""
    for o in (o for o in found["offices"] if o["office"] in seats):
        x = seats[o["office"]]
        cells = [f"<b>{num(x['candidates'])}</b>"] if not some else [
            f"<b>{num(x['led']) if o['voted'] else '–'}</b>", num(x["behind"]) if o["voted"] else "–",
            escape(share(x["votes"], o["votes"])) if x["votes"] is not None and o["votes"] else "–"]
        link = f'<a href="{addresses.area(election["slug"], o["office"], [])}">{escape(t(f"party.seat.{o["office"]}"))}</a>'
        body += f'<tr><th scope="row">{link}</th>{"".join(f"<td>{c}</td>" for c in cells)}</tr>'
    top = _row("th", [t(k) for k in ("party.seat", *(("party.led", "party.behind", "home.share") if some else ("party.candidates",)))])
    return f"<table><thead>{top}</thead><tbody>{body}</tbody></table>"


def _about(p: Row, f: Row | None) -> str:
    """What the Registrar's register says, word for word."""
    if not f:
        return ""
    since = date.fromisoformat(f["registered"])
    said = t("party.was" if f["now"] else "party.is", name=full_name(p), now=f["now"], day=f"{since.day} {since:%B %Y}")
    lines = [*((t(f"party.about.{k}"), f[k]) for k in ("symbol", "colours", "slogan", "office")),
             (t("party.about.earlier", n=len(f["earlier"])), ", ".join(f["earlier"]))]
    listed = "".join(f"<div><dt>{escape(k)}</dt><dd>{escape(words)}</dd></div>" for k, words in lines if words)
    source = f'<a href="{escape(f["source"]["link"])}" target="_blank" rel="noopener">{escape(t("party.source", date=f["source"]["date"]))}</a>'
    return f'<h2>{escape(t("party.about"))}</h2><p>{escape(said)}</p><dl class="about">{listed}</dl><p class="soft">{source}</p>'


def _regions(election: Row, found: Row) -> str:
    """The regions people know, each with its counties, for one office: the script lets people choose another."""
    offices = [o for o in found["offices"] if o["office"] in found["party"]["seats"]]
    office = next((o for o in offices if o["office"] == "mp"), offices[0])
    name, what, regions = office["office"], "led" if office["voted"] else "candidates", dict[str, list[Row]]()
    for a in found["counties"]:
        if a["races"].get(name):
            regions.setdefault(a["region"] or a["name"], []).append(a)

    def words(some: list[Row]) -> str:
        n = sum(a["seats"].get(name, {}).get(what, 0) for a in some)
        if what == "candidates":
            return "" if name == "president" else num(n)
        return t("party.leads_of", n=n, all=sum(a["races"][name] for a in some))

    def county(a: Row) -> str:
        return f'<li><a href="{escape(addresses.area(election["slug"], name, [a["slug"]]))}">{escape(a["name"])}<span>{escape(words([a]))}</span></a></li>'

    buttons = "".join(f'<button type="button" aria-pressed="{str(o == office).lower()}">{escape(t(f"party.seat.{o["office"]}"))}</button>' for o in offices)
    shows = t("party.shows_candidates") if what == "candidates" else t(f"party.leads_{'counties' if name == 'president' else 'seats'}")
    listed = "".join(f"<li><details><summary>{escape(region)}<span>{escape(words(some))}</span></summary><ul>{''.join(map(county, some))}</ul></details></li>"
                     for region, some in regions.items())
    return (f'<h2>{escape(t("party.regions"))}</h2><div class="orders where" role="group" aria-label="{escape(t("party.seat"))}">{buttons}</div>'
            f'<p class="soft">{escape(shows)}</p><ul class="regions">{listed}</ul>')
