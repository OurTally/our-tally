"""An election written straight to the tables, its stored sets, and verify/ run on them as a visitor would."""
import hashlib
import json
import subprocess
import sys
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from seat_kit import open_seats

from app import storage
from app.config import settings
from app.db import Row, audit, tx
from app.snapshots import publish

VERIFY = Path(__file__).parent.parent / "verify" / "verify.py"
GOOD: dict[str, int | None] = {"candidate_1": 60, "candidate_2": 40, "total": 100, "registered": 200, "rejected": 3,
                               "objected": 0, "disputed": 0, "valid": 100}  # fmt: skip
SECRET = 98765  # read by AI, but not accepted by anyone


def sql(query: str, *args: Any) -> list[Row]:
    with tx() as c:
        cur = c.execute(query, args)
        return cur.fetchall() if cur.description else []


class Election:
    """One ward, three stations and one seat. Results are written straight to the tables."""

    def __init__(self) -> None:
        self.id = f"t-{uuid.uuid4().hex[:12]}"
        sql("INSERT INTO elections (id, name, held_on, status) VALUES (%s, 'Test', '2027-08-10', 'open')", self.id)
        area = None
        for kind, code in (("country", "000"), ("county", "004"), ("constituency", "019"), ("ward", "0094")):
            area = sql("""INSERT INTO areas (election_id, kind, code, name, parent_id) VALUES (%s, %s, %s, 'Chewele', %s)
                          RETURNING id""", self.id, kind, code, area)[0]["id"]
        self.seat = sql("""INSERT INTO seats (election_id, office, area_id, station_form_type)
                           VALUES (%s, 'mca', %s, '36A') RETURNING id""", self.id, area)[0]["id"]
        for n in (1, 2):
            sql("INSERT INTO candidates (seat_id, ballot_order, name) VALUES (%s, %s, %s)", self.seat, n, f"Person {n}")
        with tx() as c:
            open_seats(c, self.id)
        self.forms = []
        for n in (1, 2, 3):
            station = sql("""INSERT INTO stations (election_id, ward_id, code, centre_code, centre_name, stream,
                registered_voters) VALUES (%s, %s, %s, %s, 'School', 1, 200) RETURNING id""",
                self.id, area, f"0040190094{n:03}01", f"{n:03}")[0]["id"]  # fmt: skip
            self.forms.append(sql("""INSERT INTO forms (election_id, seat_id, form_type, station_id)
                VALUES (%s, %s, '36A', %s) RETURNING id""", self.id, self.seat, station)[0]["id"])  # fmt: skip

    def arrive(self, form: int) -> str:
        version = str(sql("""INSERT INTO form_versions (form_id, sha256, storage_key, media_type, bytes, source_url,
            fetched_at) VALUES (%s, %s, 'k', 'image/jpeg', 1, 'https://example.org/form.pdf', now())
            RETURNING id""", self.forms[form], uuid.uuid4().hex * 2)[0]["id"])  # fmt: skip
        sql("UPDATE forms SET current_version_id = %s WHERE id = %s", version, self.forms[form])
        return version

    def settle(self, form: int, status: str = "ai_agreed", without: str = "", **changes: int | None) -> str:
        """A form whose numbers are all accepted, except `without`. None is a blank box."""
        version = self.arrive(form)
        cells = {f: {"as_written": "" if n is None else str(n), "value": n, "mark": "blank" if n is None else "written"}
                 for f, n in (GOOD | changes).items()}  # fmt: skip
        sql("""UPDATE form_versions SET prep = '{"gate": true}' || prep WHERE id = %s""", version)
        readings = [sql("""INSERT INTO readings (version_id, generation, pass, model, prompt_sha, images_sha, raw)
            VALUES (%s, 1, 'first_pass', %s, 'p', 'i', '{"picture": "prepared"}') RETURNING id""", version, model)[0]["id"]
            for model in ("a", "b")]  # fmt: skip
        with tx() as c:
            for f, x in cells.items():
                for reading in readings:
                    c.execute("INSERT INTO reading_values (reading_id, field, as_written, value, mark) VALUES (%s, %s, %s, %s, %s)",
                              (reading, f, *x.values()))  # fmt: skip
                if f != without:
                    c.execute("""INSERT INTO field_results (version_id, field, as_written, value, mark, settled_by, reading_ids)
                        VALUES (%s, %s, %s, %s, %s, 'ai', %s)""", (version, f, *x.values(), readings))  # fmt: skip
            c.execute("UPDATE form_versions SET votes_status = %s WHERE id = %s", (status, version))
            audit(c, "ai", "settled", {"version_id": version, "values": cells})
        return version

    def decide(self, version: str, field: str, answer: Row, by: str) -> str:
        """Three volunteers or one reviewer give this answer to a new task."""
        kind, waits = "whole_form" if field == "whole_form" else "number", "open" if by == "people" else "reviewer"
        task = str(sql("""INSERT INTO tasks (version_id, kind, field, reason, priority, answers_needed, max_answers, state)
            VALUES (%s, %s, %s, 'doubt', 1, 3, 9, %s) RETURNING id""", version, kind, field, waits)[0]["id"])  # fmt: skip
        for n in range(3 if by == "people" else 0):
            helper = sql("INSERT INTO helpers (cookie_sha, trusted) VALUES (%s, true) RETURNING id", uuid.uuid4().hex)[0]["id"]
            sql("""INSERT INTO claims (task_id, helper_id, network_sha, state, expires_at, answer, counts, answered_at)
                VALUES (%s, %s, %s, 'answered', now(), %s, true, now())""", task, helper, f"network {n}", json.dumps(answer))  # fmt: skip
        if by == "reviewer":
            staff = sql("INSERT INTO staff (handle, role) VALUES (%s, 'reviewer') RETURNING id", uuid.uuid4().hex)[0]["id"]
            sql("""INSERT INTO review_cases (task_id, staff_id, decision, reason, decided_at) VALUES (%s, %s, %s, 'r', now())""",
                task, staff, json.dumps(answer))  # fmt: skip
        sql("UPDATE tasks SET state = %s, result = %s, closed_at = now() WHERE id = %s",
            "agreed" if by == "people" else "resolved", json.dumps(answer), task)  # fmt: skip
        return task

    def copy(self, folder: Path) -> Path:
        """Everything stored for this election, as a visitor would download it."""
        for x in storage.client().list_objects_v2(Bucket=settings.s3_bucket, Prefix=f"results/{self.id}/")["Contents"]:
            path = folder / x["Key"].removeprefix(f"results/{self.id}/")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(storage.get(x["Key"]))
        return folder

    def publish(self, folder: Path) -> Path:
        name = publish(self.id)
        assert name
        return self.copy(folder) / name


@pytest.fixture
def election() -> Election:
    return Election()


@pytest.fixture
def published(election: Election, tmp_path: Path) -> Path:
    """The folder of one set: a counted form, a form with a hidden number, and a missing form."""
    election.settle(0)
    election.settle(1, "needs_people", without="candidate_2", candidate_2=SECRET)
    return election.publish(tmp_path / "copy")


def verify(*args: object) -> tuple[int, str]:
    """Run it as a visitor would, without this repository and its packages."""
    command = [sys.executable, "-E", "-s", str(VERIFY), *map(str, args)]
    done = subprocess.run(command, capture_output=True, text=True, cwd="/", check=False)
    assert not done.stderr, done.stderr
    return done.returncode, done.stdout


def load(path: Path) -> Any:
    lines = [json.loads(x) for x in path.read_text().splitlines()]
    return lines if path.suffix == ".jsonl" else lines[0]


def rows(folder: Path) -> list[Row]:
    found: list[Row] = load(folder / "stations/mca.jsonl")
    return found


def edit(folder: Path, file: str, change: Callable[[Any], None], cover_up: bool) -> None:
    """Change a file. `cover_up` also corrects the manifest, so only adding up again can find it."""
    data = load(folder / file)
    change(data)
    (folder / file).write_text("".join(json.dumps(x) + "\n" for x in (data if file.endswith("l") else [data])))
    if cover_up:
        manifest = load(folder / "manifest.json")
        manifest["files"][file]["sha256"] = hashlib.sha256((folder / file).read_bytes()).hexdigest()
        (folder / "manifest.json").write_text(json.dumps(manifest))
