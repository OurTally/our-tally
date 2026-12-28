"""What must be true in the database at every moment, worked out from the raw tables and the paper, without the app's code."""
import hashlib
from collections import defaultdict
from typing import Any

from tests.e2e.moment import OTHER, Moment, cell
from tests.e2e.paper import number
from tests.e2e.people import MARKS


def check_tables(m: Moment, wrong_on_purpose: set[tuple[str, str]]) -> None:
    now = [f["current_version_id"] for f in m.t["forms"] if f["current_version_id"]]
    assert len(set(now)) == len(now), "one file is current on two forms"
    for r in [*m.t["results"], *m.t["proposed"]]:
        where = f"{r['version_id']} {r['field']}"
        assert r["mark"] == "written" or r["value"] is None, f"a {r['mark']} box became a number: {where}"
        paper = m.papers[m.versions[r["version_id"]]["sha256"]]
        if r["field"] in paper.cells and (paper.sha, r["field"]) not in wrong_on_purpose:
            text = paper.cells[r["field"]]
            assert (r["value"], r["mark"]) == (number(text), MARKS.get(text, "written")), f"{where}: {cell(r)}, but the paper says {text!r}"
    check_evidence(m)
    check_log(m)


def check_evidence(m: Moment) -> None:
    """Every number has the agreement it needs behind it."""
    tasks, said, claims = {t["id"]: t for t in m.t["tasks"]}, defaultdict(dict), defaultdict(list)
    for x in m.t["readings"]:
        said[x["id"]][x["field"]] = x
    for k in m.t["claims"]:
        if k["state"] == "answered" and k["counts"]:
            claims[k["task_id"]].append(k)
    for r in m.t["results"]:
        where, seen = f"{r['version_id']} {r['field']}", (r["value"], r["mark"])
        if r["settled_by"] == "ai":
            pair = [said[i][r["field"]] for i in r["reading_ids"]]
            assert len({x["model"] for x in pair}) == 2 and all((x["value"], x["mark"]) == seen for x in pair), f"{where}: no two AI readings"
            continue
        if r["settled_by"] == "iebc":
            assert "filled_from_b" in m.versions[r["version_id"]]["flags"], f"{where}: not said in public"
            row = next(x for x in m.t["derived"] if x["version_id"] == r["from_version"] and x["station_id"] == m.station_of[r["version_id"]])
            assert row["cells"]["valid" if r["field"] == "total" else r["field"]]["value"] == r["value"], f"{where}: not on the B form"
            continue
        task = tasks[r["task_id"]]
        assert (task["result"][r["field"]]["value"], task["result"][r["field"]]["mark"]) == seen, f"{where} is not its task's result"
        if r["settled_by"] == "people":
            who = {(k["network_sha"], k["agent_sha"]) for k in claims[task["id"]]
                   if (k["answer"][r["field"]]["value"], k["answer"][r["field"]]["mark"]) == seen}
            enough = len(who) >= r["answers_needed"] and len({n for n, _ in who}) >= min(2, r["answers_needed"])
            assert enough, f"{where}: {len(who)} people, {r['answers_needed']} needed"
        else:
            assert any(k["task_id"] == task["id"] and k["decision"] for k in m.t["cases"]), f"{where}: no reviewer"


def check_log(m: Moment) -> None:
    """The chain holds, and replaying the log alone gives exactly the results we have: so no change was left out of it."""
    before, seq, results, current = "0" * 64, 0, dict[tuple[str, str], tuple[Any, ...]](), dict[str, str | None]()
    for r in m.t["log"]:
        made = "|".join((str(r["seq"]), r["stamp"], r["actor"], r["action"], r["text"], before))
        assert r["prev_hash"] == before and r["seq"] == seq + 1 and hashlib.sha256(made.encode()).hexdigest() == r["hash"], r
        before, seq, d, v = r["hash"], r["seq"], r["detail"], r["detail"].get("version_id")
        if r["action"] in ("settled", "corrected"):
            for f, x in (d.get("values") or {d["field"]: d["new"]}).items():
                results[v, f] = (*cell(x), r["actor"])
        elif r["action"] == "read_again":
            for f in d["removed"]:
                del results[v, f]
        elif r["action"] == "number_withdrawn":
            del results[v, d["field"]]
        elif r["action"] in ("form_received", "form_replaced"):
            current[d["form_id"]] = v
        elif r["action"] == "form_not_usable":
            current[d["form_id"]] = None
    assert results == {(r["version_id"], r["field"]): (*cell(r), r["settled_by"]) for r in m.t["results"]}, "the log misses a result"
    assert current == {f["id"]: f["current_version_id"] for f in m.t["forms"]}, "the log misses a change of file"


def check_nothing_stuck(m: Moment) -> None:
    """Only when the workers are idle: everything unfinished has a person who can finish it."""
    failed = [j for j in m.t["jobs"] if j["status"] not in ("succeeded", "todo")]
    assert not failed, f"failed jobs: {failed}"
    asked: dict[str, set[str]] = defaultdict(set)
    current = {f["current_version_id"] for f in m.t["forms"]}
    for t in m.live:
        if t in m.doubted:
            asked[t["version_id"]].add(t["field"])
        assert t["version_id"] in current or not m.versions[t["version_id"]]["form_id"], f"a task on a replaced file: {t['id']}"
    task = {t["id"]: t for t in m.t["tasks"]}
    for k in m.t["claims"]:
        assert k["state"] != "active" or task[k["task_id"]]["state"] == "open", f"a helper is kept on a closed task: {k['id']}"
    for f in m.t["forms"]:
        v = m.versions.get(f["current_version_id"])
        if v is None:
            continue
        where, live = f"{v['id']} ({f['code'] or 'ward form'}, {v['votes_status']})", asked[v["id"]]
        if f["station_id"] is None:
            assert any(d["version_id"] == v["id"] for d in m.t["derived"]) or v["failed_reason"], f"{where} was never read"
            continue
        assert v["votes_status"] not in ("received", "preprocessed", "escalated"), f"{where} waits for a job that does not exist"
        done = v["votes_status"] in ("ai_agreed", "people_confirmed")
        assert done != bool(live | set(m.proposed[v["id"]])), f"{where} has open checks {live}, proposals {set(m.proposed[v['id']])}"
        for x in (*m.votes, *OTHER):
            r = m.results[v["id"]].get(x)
            if (r is None and x != "registered") or (r and r["under_review"]):  # the register has the voters
                assert live & {x, "whole_form"} or m.proposed[v["id"]], f"{where}: nobody is asked about {x}"
