"""Reads every public page and compares it with the database, and looks for anything that should not be there."""
import csv
import io
import re
from collections import Counter
from typing import Any

from tests.e2e.moment import COUNTED, HIDDEN, OTHER, Moment, Row, cell, published
from tests.e2e.people import Caller
from tests.e2e.stack import Stack

PRIVATE = re.compile(r"\b(?:hlp|ses|clm|img|tsk|stf)_[0-9a-f]{20}|203\.0\.\d+\.9|made-up-\d|deepseek|qwen|openai|gpt-|anthropic|claude|sonnet", re.IGNORECASE)
NOTE = "a private note"  # every report in these tests carries it


class Reader(Caller):
    """Reads public pages and looks for anything that should not be there."""

    def __init__(self, stack: Stack, election: str) -> None:
        super().__init__("198.51.100.99", "public reader")
        self.stack, self.election, self.log, self.seat = stack, election, list[Row](), 0

    pages = 0

    def page(self, path: str, m: Moment) -> Any:
        self.pages += 1  # one network may read only so much
        reply = self.send("GET", path, headers={"X-Forwarded-For": f"198.51.100.{100 + self.pages // 50 % 100}"})
        assert reply.status_code == 200, f"{path}: {reply.status_code} {reply.text}"
        assert not (found := PRIVATE.search(reply.text)) and NOTE not in reply.text, f"{path} shows {found or NOTE}"
        assert not (leaks := [s["x"] for s in m.t["secrets"] if s["x"] and s["x"][:10] in reply.text]), f"{path} shows {leaks}"
        return reply.text if path.endswith(".csv") else reply.json()

    def check_total(self, m: Moment) -> Row | None:
        """The published total against the recount. None if something changed in between."""
        self.seat = self.seat or self.page(f"/elections/{self.election}/seats", m)["items"][0]["id"]
        seat = self.page(f"/results?election={self.election}&seat={self.seat}", m)
        if (self.page("/snapshots/latest", m)["audit_head"] or {"seq": 0})["seq"] != m.head:
            return None
        theirs, ours = published(seat), m.recount()
        if theirs != ours:
            wrong = {k: (theirs[k], ours[k]) for k in ours if theirs[k] != ours[k]}
            raise AssertionError(f"the public total is not the recount at audit row {m.head}: {wrong}. Since then: {Moment(self.stack).since(m)}")
        return dict(seat)

    def check(self, m: Moment, every_form: bool = False) -> None:
        """Every public view of the forms that changed since the last look. Nothing may be changing now."""
        assert self.check_total(m), "something changed while looking"
        self.check_export(m)
        changed = {r["detail"].get("version_id") for r in m.t["log"][len(self.log):]}
        self.check_public_log(m)
        for f in m.t["forms"]:
            versions = [v for v in m.versions.values() if v["form_id"] == f["id"]]
            if versions and (every_form or changed & {v["id"] for v in versions}):
                self.check_form(m, f, [v["id"] for v in versions])
        self.check_rows(m)

    def shown(self, m: Moment, version: str, field: str, x: Row, where: str) -> None:
        """A public number must be the accepted one, and hidden when there is none. So a proposal is never shown."""
        r = m.public(version).get(field)
        if r is None:
            assert x == HIDDEN, f"{where} shows {field} while it is being checked: {x}"
        elif "settled_by" in x:
            assert (*cell(x), x["settled_by"], x["under_review"]) == (*cell(r), r["settled_by"], r["under_review"]), f"{where}: {field}"

    def check_form(self, m: Moment, f: Row, versions: list[str]) -> None:
        path = f"/forms/{f['id']}"
        page, history = self.page(path, m), self.page(f"{path}/history", m)["items"]
        assert f["current_version_id"] in (None, page["version"])
        if f["station_id"]:
            assert page["tallied"] == m.counted(f), path
            cells = {v["candidate"]: v for v in page["votes"]} | {"total": page["total_valid_votes"]} | page["counts"]
            for x in (*m.votes, *OTHER):
                seen = {k: cells[x][k] for k in ("as_written", "value", "mark", "settled_by", "under_review") if k in cells[x]}
                self.shown(m, page["version"], x, seen, path)
        for k in page["marks"]:
            waits = k["field"] in m.proposed[page["version"]] or (k["field"] == "whole_form" and m.proposed[page["version"]])
            assert not waits or k["outcome"] != "confirmed", f"{path} says {k['field']} was right, but a change to it is waiting"
        assert {e["version"] for e in history if e["kind"] == "file"} == set(versions)
        fixes = {(x["version_id"], x["field"]): [] for x in m.t["corrections"]}
        for x in m.t["corrections"]:
            fixes[x["version_id"], x["field"]].append(x["new"])
        for e in history:
            for x, seen in (e.get("values") or {}).items():
                self.shown(m, e["version"], x, seen, f"{path}/history")
            if e["kind"] == "correction":
                assert e["new"] in fixes[e["version"], e["field"]] and e["field"] in m.public(e["version"])

    def check_public_log(self, m: Moment) -> None:
        """The whole log. A row that was hidden can appear later, so it is read again from the start."""
        self.log, after = [], 0
        while after is not None:
            page = self.page(f"/audit?after={after}&limit=2000", m)
            self.log += page["items"]
            after = page["next_cursor"]
        assert [r["hash"] for r in self.log] == [r["hash"] for r in m.t["log"]]
        for r in self.log:
            version = r["detail"].get("version_id")
            cells = dict(r["detail"].get("values") or r["detail"].get("removed") or {})
            if "field" in r["detail"]:
                cells[r["detail"]["field"]] = r["detail"].get("old") or r["detail"].get("new") or HIDDEN
            for x, seen in cells.items():
                assert x in m.public(version) or seen == HIDDEN, f"the log shows {x} of {version} while it is being checked"
            assert r["hidden"] or r["detail_text"], r

    def check_export(self, m: Moment) -> None:
        rows = list(csv.DictReader(io.StringIO(self.page(f"/exports/{self.election}.csv", m))))
        twice = [k for k, n in Counter((r["station_code"], r["field"]) for r in rows).items() if n > 1]
        assert not twice and len({r["station_code"] for r in rows}) == len(m.t["stations"]), f"the export repeats {twice}"
        for r in rows:
            if r["field"]:
                ours = m.public(r["version_id"]).get(r["field"])
                value = "" if ours is None or ours["value"] is None else str(ours["value"])
                assert (r["value"], r["mark"]) == (value, ours["mark"] if ours else "being_checked"), r
        for x, (ai, people, _) in ((x, v) for x, v in m.recount().items() if x in m.votes):
            total = sum(int(r["value"] or 0) for r in rows if r["field"] == x and r["tallied"] == "t")
            assert total == (ai or 0) + (people or 0), f"the export does not add up for {x}"

    def check_rows(self, m: Moment) -> None:
        """The ward form against our station forms, row by row."""
        for b in (f for f in m.t["forms"] if f["station_id"] is None and f["current_version_id"]):
            printed = {d["row_code"]: d["cells"] for d in m.t["derived"] if d["version_id"] == b["current_version_id"]}
            if not printed:
                continue
            ours = {f["code"]: f["current_version_id"] for f in m.a_forms if f["current_version_id"]}
            rows = {r["row_code"]: r for r in self.page(f"/forms/{b['id']}/comparison", m)["rows"]}
            assert set(rows) == {s["code"] for s in m.t["stations"]}
            for code, r in rows.items():
                if code not in printed:
                    assert (r["result"], r["differing"]) == ("differs", ["row_missing"]), f"row {code}"
                    continue
                version, cells = ours.get(code), printed[code]
                if version is None:
                    expected: tuple[str, set[str]] = ("station_form_missing", set())
                elif m.versions[version]["votes_status"] not in COUNTED:
                    expected = ("not_settled_yet", set())
                else:
                    a = m.results[version]
                    wrong = {x for x, p in cells.items() if (x in a or x != "registered") and (p["value"], p["mark"]) != (a[x]["value"], a[x]["mark"])
                             and not (p["mark"] == "dash_only" and a[x]["value"] == 0)}
                    same = "filled_in" if any(x["settled_by"] == "iebc" for x in a.values()) else "matches"
                    expected = ("differs" if wrong else same, wrong)
                assert (r["result"], set(r["differing"])) == expected, f"row {code}"
                for x in cells if version else ():
                    self.shown(m, version, x, r["ours"][x], f"row {code}")
                    assert x in m.public(version) or r["cells"][x] == HIDDEN, f"row {code} gives {x} away"
