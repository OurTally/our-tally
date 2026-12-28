"""Data for outsiders: files, the change log, the spreadsheet and the stored sets."""
# ruff: noqa: F401, F811 - fixtures are imported by name
import csv
import hashlib
import io
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from public_site import (
    A1,
    A2,
    Site,
    account,
    ai,
    auth,
    form_of,
    fresh_answers,
    mark,
    our_address,
    people,
    roomy_limits,
    sql,
    val,
    web,
)
from public_site import open_site as site

from app import derived, settle, snapshots, storage
from app.config import settings
from app.db import audit, tx
from app.main import app
from app.routes import open_data, public
from app.totals import totals


def test_only_public_files_are_served(web: TestClient) -> None:
    storage.put("private/key.jpg", b"secret", "image/jpeg")
    storage.put("derived/abc/1/row.jpg", b"crop", "image/jpeg")
    assert web.get("/files/derived/abc/1/row.jpg").content == b"crop"
    for key in ("private/key.jpg", "derived/%2e%2e/private/key.jpg", "derived/x/..%2f..%2fprivate/key.jpg", "derived/abc/1/x.html",
                "originals/" + "0" * 64 + ".jpg", "derived/abc/1/none.jpg"):
        assert web.get(f"/files/{key}").status_code == 404, key


def test_the_log_can_be_verified(site: Site) -> None:
    v = site.settled()
    rows: list[Any] = []
    while more := site.web.get("/audit", params={"limit": 2000, "after": rows[-1]["seq"] if rows else 0}).json()["items"]:
        rows += more  # other tests have filled more than one page
    before = "0" * 64
    for r in rows:
        assert r["prev_hash"] == before
        before = r["hash"]
        if not r["hidden"]:
            text = "|".join([str(r["seq"]), r["at"], r["actor"], r["action"], r["detail_text"], r["prev_hash"]])
            assert r["hash"] == hashlib.sha256(text.encode()).hexdigest()
    assert any(not r["hidden"] and r["action"] == "settled" and r["detail"]["version_id"] == v for r in rows)


def test_a_formula_in_the_csv_is_made_harmless() -> None:
    from app.routes.open_data import safe

    shown = {x: sql(f"SELECT {safe('x')} AS y FROM (SELECT %s::text AS x)", x)[0]["y"]
             for x in ("=1+1", "-2+3", "@a", "\t=1", "---045", "-", "5", None)}
    assert shown == {"=1+1": "'=1+1", "-2+3": "'-2+3", "@a": "'@a", "\t=1": "'\t=1", "---045": "---045", "-": "-", "5": "5",
                     None: None}


def test_the_stored_set_can_be_checked_through_the_api(site: Site, tmp_path: Path) -> None:
    site.settled()
    hidden = site.version(site.upload(A2))
    ai(hidden, (33, 44))
    sql("UPDATE form_versions SET votes_status = 'needs_people' WHERE id = %s", hidden)
    sql("DELETE FROM field_results WHERE version_id = %s AND field = 'candidate_1'", hidden)
    site.status("open")
    snapshots.publish_results(0)
    mine = next(e for e in site.web.get("/snapshots/latest").json()["elections"] if e["id"] == site.id)
    pointer = site.web.get(f"{mine['results_url']}/latest.json")
    assert pointer.json()["snapshot"] == mine["snapshot"] and pointer.headers["cache-control"] == "public, max-age=60"
    manifest = site.web.get(f"{mine['results_url']}/{mine['snapshot']}/manifest.json")
    assert "immutable" in manifest.headers["cache-control"]
    for name, data in (("latest.json", pointer), (f"{mine['snapshot']}/manifest.json", manifest), *(
            (f"{mine['snapshot']}/{f}", site.web.get(f"{mine['results_url']}/{mine['snapshot']}/{f}")) for f in manifest.json()["files"])):
        assert data.status_code == 200
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes(data.content)
    done = subprocess.run([sys.executable, "-E", "-s", "verify/verify.py", str(tmp_path)], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stdout
    rows = (tmp_path / mine["snapshot"] / "stations/president.jsonl").read_text()
    assert '"value": 33' not in rows and '"value": 44' in rows and '"value": 45' in rows  # only the 33 is in doubt
    for bad in (f"results/{site.id}/../x.json", f"results/{site.id}/x/manifest.json", "results/latest.json"):
        assert site.web.get(f"/files/{bad}").status_code == 404


def csv_rows(site: Site) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(site.web.get(f"/exports/{site.id}.csv").text)))


def stored(site: Site, file: str) -> str:
    folder = json.loads(storage.get(f"results/{site.id}/latest.json"))["snapshot"]
    return storage.get(f"results/{site.id}/{folder}/{file}").decode()


def log_rows(site: Site, version: str) -> list[Any]:
    after = sql("SELECT min(seq) - 1 AS n FROM audit_log WHERE detail->>'version_id' = %s", version)[0]["n"]
    items = site.web.get("/audit", params={"after": after, "limit": 2000}).json()["items"]
    return [r for r in items if r["detail"].get("version_id") == version]


def test_the_salt_goes_with_the_hidden_text_and_comes_back(site: Site) -> None:
    v = site.version(site.upload())
    cell = {"as_written": "123", "value": 123, "mark": "written"}

    def salt_of(action: str) -> str:
        return str(sql("SELECT detail->>'salt' AS salt FROM audit_log WHERE action = %s AND detail->>'version_id' = %s", action, v)[0]["salt"])

    with tx() as c:
        audit(c, "test", "salted", {"version_id": v, "field": "candidate_1", "new": cell})
        audit(c, "test", "nothing_hidden", {"version_id": v})
    site.status("open")
    assert snapshots.publish(site.id)
    row = next(r for r in log_rows(site, v) if r["action"] == "salted")
    assert row["hidden"] and row["detail_text"] is None and "salt" not in row["detail"]
    log = stored(site, "audit.jsonl")
    assert salt_of("salted") not in log and salt_of("nothing_hidden") in log
    assert next(r for r in log_rows(site, v) if r["action"] == "nothing_hidden")["detail"]["salt"] == salt_of("nothing_hidden")
    ai(v)
    row = next(r for r in log_rows(site, v) if r["action"] == "salted")
    assert not row["hidden"] and row["detail"]["salt"] == salt_of("salted")
    text = "|".join([str(row["seq"]), row["at"], row["actor"], row["action"], row["detail_text"], row["prev_hash"]])
    assert hashlib.sha256(text.encode()).hexdigest() == row["hash"]


@pytest.mark.parametrize("sign", "=+-@\uff1d\uff0b\uff0d\uff20")
def test_a_formula_is_harmless_also_in_full_width(site: Site, sign: str) -> None:
    sql("UPDATE stations SET centre_name = %s WHERE election_id = %s", f"{sign}SUM(1)", site.id)
    assert {r["station_name"] for r in csv_rows(site)} == {f"'{sign}SUM(1)"}


def test_the_last_changes_before_and_after_closing_are_published(site: Site) -> None:
    def sets() -> int:
        return len(storage.client().list_objects_v2(Bucket=settings.s3_bucket, Prefix=f"results/{site.id}/",
                                                    Delimiter="/").get("CommonPrefixes", []))

    site.status("open")
    v = site.settled(A1)
    snapshots.publish_results(0)
    site.settled(A2)
    site.status("closed")
    snapshots.publish_results(1)
    assert sets() == 2 and json.loads(stored(site, "totals.json"))["seats"][0]["tallied"] == 2
    snapshots.publish_results(2)
    assert sets() == 2
    with tx() as c:
        settle.open_task(c, v, "number", "rejected", "audit")
    people(v, "rejected", val(3))  # a check that ends after closing
    snapshots.publish_results(3)
    assert sets() == 3


def test_a_comparison_says_whether_the_table_was_read(site: Site) -> None:
    b = site.version(site.upload("004019000000000", form="34B"))
    form = form_of(b)

    def state() -> tuple[Any, ...]:
        r = site.web.get(f"/forms/{form}/comparison").json()
        d = site.web.get(f"/elections/{site.id}/differences").json()
        return r["table_state"], r["flags"], len(r["rows"]), d["not_compared"]

    assert state() == ("waiting", [], 0, {"waiting": 1, "could_not_be_read": 0})
    sql("UPDATE form_versions SET failed_reason = 'x' WHERE id = %s", b)
    assert state() == ("could_not_be_read", [], 0, {"waiting": 0, "could_not_be_read": 1})
    row = {f: val(n) for f, n in {"registered": 500, "candidate_1": 45, "candidate_2": 55, "valid": 100, "rejected": 3}.items()}
    with tx() as c:
        derived.store_rows(c, b, [(A1, row), ("total", row)])
        derived.compare_form(c, b)
    sql("UPDATE form_versions SET failed_reason = NULL, flags = '{row_sums_differ}' WHERE id = %s", b)
    found = state()
    assert found[:2] == ("read", ["row_sums_differ"]) and found[2] > 0 and found[3] == {"waiting": 0, "could_not_be_read": 0}
