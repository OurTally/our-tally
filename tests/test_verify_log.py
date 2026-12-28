"""verify/ compares the station rows with the change log."""
# ruff: noqa: F401, F811 - fixtures are imported by name
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest
from public_site import A1, A2, Site, account, auth, fresh_answers, mark, our_address, roomy_limits, station, web
from public_site import open_site as site

from app import snapshots, storage
from app.config import settings
from app.totals import totals

VERIFY = Path(__file__).parent.parent / "verify/verify.py"


@pytest.mark.parametrize("later_set", [False, True])
def test_verify_compares_the_rows_with_the_change_log(site: Site, tmp_path: Path, later_set: bool) -> None:
    def verify(folder: Path) -> tuple[int, str]:
        done = subprocess.run([sys.executable, "-E", "-s", str(VERIFY), str(folder)], capture_output=True, text=True, cwd="/", check=False)
        assert not done.stderr, done.stderr
        return done.returncode, done.stdout

    site.status("open")
    site.settled(A1)
    name = snapshots.publish(site.id)
    if later_set:
        site.settled(A2)
        name = snapshots.publish(site.id)
    for x in storage.client().list_objects_v2(Bucket=settings.s3_bucket, Prefix=f"results/{site.id}/")["Contents"]:
        path = tmp_path / x["Key"].removeprefix(f"results/{site.id}/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(storage.get(x["Key"]))
    folder = tmp_path / str(name)
    code, text = verify(folder)
    assert code == 0 and f"{16 if later_set else 8} number(s) in the station rows are the ones in the change log" in text, text

    # Move votes between two candidates in the rows and the totals, and correct the manifest.
    rows = [json.loads(x) for x in (folder / "stations/president.jsonl").read_text().splitlines()]
    moved = next(r for r in rows if r["station_code"] == A1)
    moved["fields"]["candidate_1"].update(value=54, as_written="054")
    moved["fields"]["candidate_2"].update(value=46, as_written="046")
    (folder / "stations/president.jsonl").write_text("".join(json.dumps(x) + "\n" for x in rows))
    totals = json.loads((folder / "totals.json").read_text())
    for k, more in zip(totals["seats"][0]["candidates"], (9, -9), strict=True):
        k["ai_agreed"] += more
    (folder / "totals.json").write_text(json.dumps(totals) + "\n")
    manifest = json.loads((folder / "manifest.json").read_text())
    for file in ("stations/president.jsonl", "totals.json"):
        manifest["files"][file]["sha256"] = hashlib.sha256((folder / file).read_bytes()).hexdigest()
    (folder / "manifest.json").write_text(json.dumps(manifest))
    code, text = verify(folder)
    assert code == 1 and "the station row says 54, but the change log says 45" in text, text
