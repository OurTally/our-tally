"""The whole database at one moment, and the public totals worked out again from it, sharing no code with the app."""
from collections import defaultdict
from typing import Any

from tests.e2e.paper import Paper
from tests.e2e.stack import Stack

Row = dict[str, Any]
COUNTED = ("ai_agreed", "people_confirmed", "under_review")
OTHER = ("total", "registered", "rejected", "objected", "disputed", "valid")
HIDDEN = {"mark": "being_checked"}
SQL = {
    "forms": "SELECT f.*, s.code, s.registered_voters FROM forms f LEFT JOIN stations s ON s.id = f.station_id",
    "versions": "SELECT * FROM form_versions", "results": "SELECT * FROM field_results", "proposed": "SELECT * FROM proposed_results",
    "tasks": "SELECT * FROM tasks", "claims": "SELECT k.*, s.agent_sha FROM claims k LEFT JOIN helper_sessions s ON s.id = k.session_id",
    "stations": "SELECT * FROM stations", "candidates": "SELECT * FROM candidates ORDER BY ballot_order",
    "comparisons": "SELECT * FROM comparisons", "derived": "SELECT * FROM derived_rows", "cases": "SELECT * FROM review_cases",
    "readings": "SELECT r.id, r.model, r.version_id, v.field, v.value, v.mark FROM readings r JOIN reading_values v ON v.reading_id = r.id",
    "jobs": "SELECT queue_name, status::text, args FROM procrastinate_jobs", "corrections": "SELECT * FROM corrections",
    "secrets": "SELECT cookie_sha AS x FROM helpers UNION SELECT network_sha FROM helper_sessions UNION SELECT agent_sha FROM helper_sessions "
               "UNION SELECT reporter_sha FROM reports UNION SELECT network_sha FROM reports",
    "log": """SELECT *, to_char(at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') AS stamp, detail::text AS text
              FROM audit_log ORDER BY seq""",
}


def cell(r: Row) -> tuple[Any, ...]:
    return r["as_written"], r["value"], r["mark"]


class Moment:
    """The whole database at one moment."""

    def __init__(self, stack: Stack) -> None:
        self.papers: dict[str, Paper] = stack.eyes.papers
        with stack.db() as c:
            self.t: dict[str, list[Row]] = {name: c.execute(sql).fetchall() for name, sql in SQL.items()}  # type: ignore[arg-type]
        self.versions = {v["id"]: v for v in self.t["versions"]}
        self.results: dict[str, dict[str, Row]] = defaultdict(dict)
        self.proposed: dict[str, dict[str, Row]] = defaultdict(dict)
        for name, into in (("results", self.results), ("proposed", self.proposed)):
            for r in self.t[name]:
                into[r["version_id"]][r["field"]] = r
        self.shown: dict[str, dict[str, Row]] = {}
        self.live = [t for t in self.t["tasks"] if t["state"] in ("open", "reviewer") and t["reason"] != "known"]
        # Spot checks of numbers nobody doubts change nothing in public until they are answered.
        self.doubted = [t for t in self.live if t["reason"] != "audit" or t["disputed"]]
        self.votes = [f"candidate_{k['ballot_order']}" for k in self.t["candidates"]]
        self.head = self.t["log"][-1]["seq"] if self.t["log"] else 0
        self.a_forms = [f for f in self.t["forms"] if f["form_type"].endswith("A")]

    def counted(self, f: Row) -> bool:
        """Should this station form be in the total? More votes than voters needs a reviewer's word."""
        v, r = self.versions.get(f["current_version_id"]), self.results[f["current_version_id"]]
        if v is None or v["votes_status"] not in COUNTED or not set(self.votes) | set(OTHER) <= set(r):
            return False
        votes = max(sum(r[x]["value"] or 0 for x in self.votes), r["total"]["value"] or 0, r["valid"]["value"] or 0)
        return votes + (r["rejected"]["value"] or 0) <= f["registered_voters"] or r["total"]["settled_by"] == "reviewer"

    def public(self, version: str) -> dict[str, Row]:
        """The numbers everyone may see. Votes and their totals add up to each other, so on a form that is not counted all
        of them are hidden while one is being checked: otherwise anyone could work it out. Any other number there is hidden
        while someone is asked about it."""
        if version not in self.shown:
            summed, r = {*self.votes, "total", "valid"}, self.results[version]
            form = next((f for f in self.a_forms if f["current_version_id"] == version), None)
            asked = {t["field"] for t in self.live if t["version_id"] == version}
            hide = set(r) & asked if "whole_form" not in asked else set(r)
            if hide & summed or not summed <= set(r):
                hide |= summed
            if form and self.counted(form):
                hide = set()
            self.shown[version] = {x: v for x, v in r.items() if x not in hide}
        return self.shown[version]

    def since(self, before: "Moment") -> list[Any]:
        """What changed after `before`, for a message about a change that has no audit row."""
        out: list[Any] = []
        for name in ("versions", "tasks", "stations"):
            old = {r["id"]: r for r in before.t[name]}
            out += [(name, r["id"], {k: (v, r[k]) for k, v in old[r["id"]].items() if v != r[k]})
                    for r in self.t[name] if r["id"] in old and r != old[r["id"]]]
        return out

    def recount(self) -> Row:
        forms = [f for f in self.a_forms if self.counted(f)]
        assert len({f["station_id"] for f in forms}) == len(forms), "a station is counted twice"
        out: Row = {"tallied": len(forms), "forms_total": len(self.t["stations"]),
                    "missing": len(self.t["stations"]) - sum(f["current_version_id"] is not None for f in self.a_forms),
                    "under_review": sum(self.versions[f["current_version_id"]]["votes_status"] == "under_review" for f in forms)}
        for x in self.votes:
            rows = [self.results[f["current_version_id"]][x] for f in forms]
            by = {who: [r["value"] for r in rows if (r["settled_by"] == "ai") == who and r["value"] is not None] for who in (True, False)}
            # Nobody's number is null, never zero.
            out[x] = tuple(sum(v) if v else None for v in (by[True], by[False])) + (sum(r["mark"] != "written" for r in rows),)
        # Turnout is only about forms where every number it needs is written, and the voters of those same stations.
        full = []
        for f in forms:
            r = self.results[f["current_version_id"]]
            if all(r[x]["mark"] == "written" for x in (*self.votes, "rejected")):
                full.append((f["registered_voters"], sum(r[x]["value"] for x in (*self.votes, "rejected"))))
        out |= {"turnout_forms": len(full), "voted": sum(v for _, v in full) if full else None,
                "turnout_registered_voters": sum(n for n, _ in full) if full else None}
        out["turnout"] = round(out["voted"] / out["turnout_registered_voters"], 4) if full else None
        return out | {"registered_voters": sum(s["registered_voters"] for s in self.t["stations"])}


def published(seat: Row) -> Row:
    out = {k: seat[k] for k in ("tallied", "forms_total", "missing", "under_review")}
    for k in seat["candidates"]:
        out[k["candidate"]] = (k["ai_agreed"], k["people_confirmed"], k["stations_without_a_number"])
    return out | {k: seat[k] for k in ("turnout_forms", "voted", "turnout", "turnout_registered_voters", "registered_voters")}
