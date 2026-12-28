"""Forms with some numbers settled and others still being asked about."""
# ruff: noqa: F401, F811 - fixtures are imported by name
import csv
import io
import json
import re
from typing import Any

import pytest
from public_site import Site, account, auth, fresh_answers, mark, our_address, roomy_limits, sql, val, web
from public_site import open_site as site

from app import settle, snapshots, storage
from app.db import audit, tx
from app.main import app
from app.settle import Value

VOTES = {"candidate_1": val(123), "candidate_2": val(234), "total": val(357), "valid": val(357), "registered": val(500),
         "rejected": val(3), "objected": val(0), "disputed": val(0)}


def ai_partly(version: str, values: dict[str, Value], doubt: list[str]) -> None:
    """A task for each doubt, the rest settled by two models, as app/workers does it."""
    with tx() as c:
        empty = [f for f, x in values.items() if x.mark == "blank"]
        c.execute("UPDATE form_versions SET prep = %s::jsonb WHERE id = %s",
                  (json.dumps({"gate": True, "empty_boxes": empty}), version))
        settle.advance(c, version, 1, "preprocessed")
        for model in ("a", "b"):
            r = c.execute("""INSERT INTO readings (version_id, generation, pass, model, prompt_sha, images_sha, raw)
                VALUES (%s, 1, 'first_pass', %s, 'p', 'i', '{"picture": "prepared"}') RETURNING id""", (version, model)).fetchone()
            assert r
            for f, x in values.items():
                n = None if x.value is None else x.value + (f in doubt and model == "b")
                c.execute("INSERT INTO reading_values (reading_id, field, as_written, value, mark) VALUES (%s, %s, %s, %s, %s)",
                          (r["id"], f, x.as_written, n, x.mark))
        for f in doubt:
            settle.open_task(c, version, "number", f, "doubt", generation=1)
        assert settle.settle_ai(c, version, 1, {f: x for f, x in values.items() if f not in doubt})


def csv_rows(site: Site) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(site.web.get(f"/exports/{site.id}.csv").text)))


def stored(site: Site, file: str) -> str:
    folder = json.loads(storage.get(f"results/{site.id}/latest.json"))["snapshot"]
    return storage.get(f"results/{site.id}/{folder}/{file}").decode()


def log_rows(site: Site, version: str) -> list[Any]:
    after = sql("SELECT min(seq) - 1 AS n FROM audit_log WHERE detail->>'version_id' = %s", version)[0]["n"]
    items = site.web.get("/audit", params={"after": after, "limit": 2000}).json()["items"]
    return [r for r in items if r["detail"].get("version_id") == version]


def test_flags_say_nothing_about_a_number_being_checked(site: Site) -> None:
    v = site.version(site.upload())
    site.status("open")
    ai_partly(v, VOTES | {"total": Value("", None, "blank")}, ["candidate_1"])
    mark(site.web, v, field="total")
    sql("UPDATE form_versions SET flags = '{total_left_blank,sums_differ}' WHERE id = %s", v)
    f = site.form(v)
    assert f["total_valid_votes"] == {"mark": "being_checked"} and f["flags"] == ["sums_differ"]  # why it is not in the tally
    assert {r["flags"] for r in csv_rows(site) if r["version_id"] == v} == {"sums_differ"}
    assert snapshots.publish(site.id)
    assert "total_left_blank" not in stored(site, "flags.json") + stored(site, "stations/president.jsonl")
    assert "sums_differ" in stored(site, "flags.json")


@pytest.mark.parametrize("problem", ["wrong_number", "wrong_form"])
def test_any_number_being_asked_about_is_hidden_on_an_uncounted_form(site: Site, problem: str) -> None:
    v = site.version(site.upload())
    site.status("open")
    ai_partly(v, VOTES | {"rejected": val(77)}, ["candidate_1"])
    assert site.form(v)["counts"]["rejected"]["value"] == 77
    mark(site.web, v, problem=problem, field="rejected" if problem == "wrong_number" else None)
    form = site.form(v)
    assert form["counts"]["rejected"] == {"mark": "being_checked"}
    assert (form["counts"]["registered"] == {"mark": "being_checked"}) is (problem == "wrong_form")
    assert snapshots.publish(site.id)
    shown = [json.dumps(form["counts"]), json.dumps([x.get("values") for x in site.web.get(f"/forms/{form['id']}/history").json()["items"]]),
             json.dumps([r["detail"] for r in log_rows(site, v)]),
             json.dumps([json.loads(x)["fields"] for x in stored(site, "stations/president.jsonl").splitlines()]),
             json.dumps([r["value"] + " " + r["as_written"] for r in csv_rows(site) if r["version_id"] == v])]
    assert not [x for x in shown if re.search(r"(?<!\w)0?77(?!\w)", x)]
