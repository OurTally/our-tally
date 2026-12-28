# ruff: noqa: F401, F811
"""An election that is still being set up does not exist for the public. Only admins see it."""
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from public_site import (
    A1,
    Site,
    account,
    auth,
    form_of,
    fresh_answers,
    our_address,
    photo,
    roomy_limits,
    site,
    sql,
    web,
)

from app import snapshots, storage


def links(site: Site, version: str) -> list[str]:
    """Every public address about this election, or about something in it."""
    e, form = site.id, form_of(version)
    seat = sql("SELECT id FROM seats WHERE election_id = %s", e)[0]["id"]
    county = sql("SELECT id FROM areas WHERE election_id = %s AND kind = 'county'", e)[0]["id"]
    stream = sql("SELECT id FROM stations WHERE election_id = %s AND code = %s", e, A1)[0]["id"]
    ward_form = form_of(site.version(site.upload("004019009400000", form="34B")))
    return [f"/elections/{e}/areas", f"/elections/{e}/areas?parent={county}&office=president", f"/elections/{e}/seats",
            f"/elections/{e}/seats/{seat}", f"/elections/{e}/differences", f"/places?election={e}", f"/places?election={e}&q=a",
            f"/results?election={e}&seat={seat}", f"/results?election={e}&seat={seat}&area={county}", f"/stations/{stream}",
            f"/forms/{form}", f"/forms/{form}/history", f"/forms/{form}/image", f"/forms/{ward_form}/comparison",
            f"/exports/{e}.csv", f"/files/results/{e}/latest.json"]


def lists(site: Site) -> dict[str, Any]:
    """What the lists over all elections say about this one."""
    get = site.web.get
    return {"elections": [x["id"] for x in get("/elections", params={"limit": 2000}).json()["items"] if x["id"] == site.id],
            "sets": [x["id"] for x in get("/snapshots/latest").json()["elections"] if x["id"] == site.id],
            "stations": get("/stations", params={"election": site.id}).json()["items"]}


def test_nothing_of_a_draft_is_public(site: Site) -> None:
    v = site.version(site.upload())
    addresses = links(site, v)
    seen = {a: site.web.get(a) for a in addresses}
    assert {a: r.status_code for a, r in seen.items()} == dict.fromkeys(addresses, 404)
    assert not [a for a, r in seen.items() if site.id in r.text or "draft" in r.text]
    assert lists(site) == {"elections": [], "sets": [], "stations": []}
    # Without the election's name, its stations are not in the list of all stations either.
    last = sql("SELECT min(id) - 1 AS n FROM stations WHERE election_id = %s", site.id)[0]["n"]
    assert site.web.get("/stations", params={"cursor": str(last)}).json()["items"] == []
    # The scraper still sees what it set up.
    assert site.web.get(f"/elections/{site.id}/setup", headers=site.auth).json()["loaded"]["polling_stations"] == 3

    site.status("open")
    now = {a: site.web.get(a).status_code for a in addresses}
    assert {a for a, code in now.items() if code != 200} <= {addresses[-1], *(a for a in addresses if "comparison" in a)}
    assert len(lists(site)["stations"]) == 3 and lists(site)["elections"] == lists(site)["sets"] == [site.id]


def log_of(site: Site, start: int) -> list[Any]:
    return list(site.web.get("/audit", params={"after": start, "limit": 2000}).json()["items"])


def test_the_log_says_nothing_of_a_draft_until_it_opens(site: Site, tmp_path: Path) -> None:
    start = sql("SELECT min(seq) - 1 AS n FROM audit_log WHERE detail->>'election_id' = %s", site.id)[0]["n"]
    v = site.version(site.upload(data=photo()))
    early = log_of(site, start)
    ours = [r for r in early if r["hidden"]]
    assert len(ours) >= 7 and all(r["detail"] == {} and r["detail_text"] is None and r["hash"] for r in ours)
    assert site.id not in json.dumps(early) and v not in json.dumps(early)
    # The set of another election holds the whole log, and can still be checked.
    sql("INSERT INTO elections (id, name, held_on, status) VALUES (%s, 'Other', '2027-08-10', 'open')", f"{site.id}-b")
    name = snapshots.publish(f"{site.id}-b")
    place = f"results/{site.id}-b/{name}"
    log = storage.get(f"{place}/audit.jsonl").decode()
    assert f'"{site.id}"' not in log and v not in log
    for file in ("manifest.json", *json.loads(storage.get(f"{place}/manifest.json"))["files"]):
        (tmp_path / file).parent.mkdir(exist_ok=True)
        (tmp_path / file).write_bytes(storage.get(f"{place}/{file}"))
    done = subprocess.run([sys.executable, "-E", "-s", "verify/verify.py", str(tmp_path)], capture_output=True, text=True, check=False)
    assert "not open yet" in done.stdout and "The change log is unbroken" in done.stdout, done.stdout

    site.status("open")
    late = log_of(site, start)
    assert [r["hash"] for r in late] == [r["hash"] for r in early] and site.id in json.dumps(late) and v in json.dumps(late)
