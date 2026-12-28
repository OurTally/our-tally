"""Adding every total up again from the station rows. Part of verify.py."""
import json
from collections import Counter, defaultdict

from problems import ok, problem, problems, show
from read_set import lines

OTHER_VOTES = ("total", "valid", "rejected")
SETTLED = ("ai_agreed", "people_confirmed", "under_review")
# Where the digits of a station code name its county, constituency and ward.
DIGITS = {"country": slice(0, 0), "county": slice(0, 3), "constituency": slice(3, 6), "ward": slice(6, 10)}


class Seat:
    """What the station rows of one seat add up to. Rows are added one at a time and not kept: the whole country has
    hundreds of thousands."""

    def __init__(self, seat):
        self.names = [k["candidate"] for k in seat["candidates"]]
        self.codes, self.flagged, self.miscalled = set(), {}, []
        self.votes = {n: [None, None, 0] for n in self.names}  # read by AI, confirmed by people, forms without a number
        self.counts = Counter()
        self.voted = self.register = None

    def add(self, row, voters):
        fields, code = row["fields"], row["station_code"]
        self.codes.add(code)
        if row["flags"]:
            self.flagged[code] = row["flags"]
        over, tallied, confirmed = "over_register" in row["flags"], row["tallied"], False
        if tallied:
            for n in self.names:
                x, sums = fields[n], self.votes[n]
                if x["mark"] != "being_checked":
                    who = 0 if x.get("settled_by") == "ai" else 1
                    sums[who] = add(sums[who], x["value"])
                    sums[2] += x["mark"] != "written"
            confirmed = row["votes_status"] == "people_confirmed" and all(
                fields[f].get("settled_by") != "ai" for f in (*self.names, *OTHER_VOTES))
            needed = [fields[f] for f in (*self.names, "rejected")]
            if voters and all(x["mark"] == "written" for x in needed):  # a blank leaves the form out of both sides
                self.counts["turnout_forms"] += 1
                self.voted = add(self.voted, sum(x["value"] for x in needed))
                self.register = add(self.register, voters)
        self.counts.update(tallied=tallied, confirmed=confirmed, missing=row["version_id"] is None, held=over and not tallied,
                           under_review=tallied and row["votes_status"] == "under_review", over_register=tallied and over,
                           registered_voters=voters)
        if row["confirmed"] != confirmed:
            self.miscalled.append((code, row["confirmed"]))


def add(total, value):
    """None when nobody wrote a number, which is not the same as zero."""
    return total if value is None else (total or 0) + value


def check_results(files, tell):
    """`tell` is given every station row, so that the files are read only once."""
    seats = {s["seat_id"]: s for s in json.loads(files["candidates.json"][0].read_bytes())}
    voters, inside = {}, defaultdict(set)  # the stations of every area
    for s in lines(files["register.jsonl"][0]):
        code = s["code"]
        if code in voters:
            problem(f"Station {code} is in the register twice.")
        voters[code] = s["registered_voters"]
        for kind, digits in DIGITS.items():
            inside[kind, code[digits]].add(code)
    ours = {i: Seat(s) for i, s in seats.items()}
    for name in sorted(files):
        if name.startswith("stations/"):
            for row in lines(files[name][0], f"adding up {name}"):
                code, seat = row["station_code"], ours[row["seat_id"]]
                where = f"Station {code}, {seats[row['seat_id']]['office']}"
                if code in seat.codes:
                    problem(f"{where}: listed twice, so its votes could count twice.")
                check_row(where, row, seats[row["seat_id"]], voters.get(code, 0))
                seat.add(row, voters.get(code, 0))
                tell(row)
    check_flags(json.loads(files["flags.json"][0].read_bytes()), ours)
    published = {s["seat"]["id"]: s for s in json.loads(files["totals.json"][0].read_bytes())["seats"]}
    if set(published) != set(seats):
        problem("The totals and the list of candidates do not cover the same seats.")
    before = len(problems)
    for seat_id in seats.keys() & published.keys():
        area = seats[seat_id]["area"]
        stations = inside["country", ""] if area["kind"] == "country" else inside[area["kind"], area["code"]]
        check_seat(seats[seat_id], published[seat_id], ours[seat_id], stations)
    if len(problems) == before:
        n = sum(s.counts["tallied"] for s in ours.values())
        ok(f"Every total of {len(seats)} seat(s) is right, added up again from {n} tallied station form(s).")


def check_row(where, row, seat, registered):
    """The numbers follow the rules, and the form is tallied only when it should be."""
    fields = row["fields"]
    for field, x in fields.items():
        if x["mark"] == "being_checked":
            if set(x) != {"mark"}:
                problem(f"{where}: {field} is still being checked, but more than that was published.")
        elif (x["mark"] == "written") != (type(x["value"]) is int and x["value"] >= 0):
            problem(f"{where}: {field} is marked {x['mark']!r} but has the value {x['value']!r}. Blank is never zero.")
    names = [k["candidate"] for k in seat["candidates"]]
    adding_up = {x["mark"] == "being_checked" for f, x in fields.items() if f in names or f in ("total", "valid")}
    if len(adding_up) == 2:
        problem(f"{where}: some votes are published while others are being checked, so those could be worked out.")
    done = all(fields.get(f, {"mark": "being_checked"})["mark"] != "being_checked" for f in names)
    held = "over_register" in row["flags"] and not row["approved_by_reviewer"]
    if row["tallied"] != (row["votes_status"] in SETTLED and done and not held):
        problem(f"{where}: {'tallied, but should not be' if row['tallied'] else 'should be tallied, but is not'}.")
    votes = max(sum(number(fields, f) for f in names), number(fields, "total"), number(fields, "valid"))
    if row["tallied"] and votes + number(fields, "rejected") > registered and not row["approved_by_reviewer"]:
        problem(f"{where}: tallied with more votes than registered voters, and no reviewer approved that.")


def number(fields, field):
    return fields.get(field, {}).get("value") or 0


def check_flags(published, ours):
    listed = {(f["seat_id"], f["station_code"]): f["flags"] for f in published if f["station_code"]}
    found = {(seat, code): flags for seat, s in ours.items() for code, flags in s.flagged.items()}
    for seat, code in sorted(listed.keys() | found.keys()):
        if listed.get((seat, code)) != found.get((seat, code)):
            problem(f"Station {code}, seat {seat}: flags.json and the station row name different faults.")


def check_seat(seat, published, sums, inside):
    title = f"{seat['office']}, {seat['area']['name']}"
    if inside != sums.codes:
        problem(f"{title}: {len(inside - sums.codes)} station(s) in the register have no row, "
                f"and {len(sums.codes - inside)} row(s) are for stations that do not vote for this seat.")
    ours, theirs = {}, {}
    for k in seat["candidates"]:
        ours.update(candidate_lines(k, sums.votes[k["candidate"]]))
    for k in published["candidates"]:
        theirs.update(candidate_lines(k, [k["ai_agreed"], k["people_confirmed"], k["stations_without_a_number"]]))
    if [(k["candidate"], k["name"], k["party"]) for k in published["candidates"]] != [
            (k["candidate"], k["name"], k["party"]) for k in seat["candidates"]]:
        problem(f"{title}: the totals and the list of candidates name different people.")
    for code, called in sums.miscalled:
        problem(f"{title}, station {code}: {'marked' if called else 'not marked'} as confirmed, "
                "but who settled its numbers says otherwise.")
    count, forms = sums.counts, len(sums.codes)
    figures = {k: count[k] for k in ("tallied", "confirmed", "missing", "held", "under_review", "turnout_forms", "over_register")}
    figures.update(forms_total=forms, waiting=forms - count["tallied"] - count["missing"], voted=sums.voted,
                   turnout_registered_voters=sums.register, turnout=round(sums.voted / sums.register, 4) if sums.register else None,
                   registered_voters=count["registered_voters"] if forms else None)
    ours.update(figures)
    theirs.update({k: published.get(k) for k in figures})
    for what in sorted(ours.keys() | theirs.keys()):
        if ours.get(what) != theirs.get(what):
            problem(f"{title}: {what.replace('_', ' ')}: published {show(theirs.get(what))}, "
                    f"but the station rows give {show(ours.get(what))}.")


def candidate_lines(k, votes):
    whats = ("votes read by AI and not checked by a person", "votes confirmed by people", "stations without a number")
    return {f"{k['name']} ({k['candidate']}), {what}": n for what, n in zip(whats, votes)}
