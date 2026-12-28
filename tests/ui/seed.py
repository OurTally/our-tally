"""Fill a throwaway database with made-up data, to try the pages against the real API.
TEST_DB=test_ui uv run python -m tests.ui.seed       prints one invite link for an admin and two for reviewers
Then start it with the same settings: see the RUN line this prints."""
import os
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import cv2
import psycopg

NAME = os.environ.get("TEST_DB", "test_ui")
assert NAME.startswith("test_")
SERVER = os.environ.get("TEST_SERVER", "postgresql://ourtally:ourtally@127.0.0.1:55432")
SITE = "http://localhost:58111"
ENV = {"DATABASE_URL": f"{SERVER}/{NAME}", "S3_BUCKET": f"{NAME.replace('_', '-')}-forms", "OPENROUTER_API_KEY": "",
       "SITE_URL": SITE, "LOCAL": "true"}
os.environ |= ENV

from psycopg.types.json import Jsonb

from app import settle, storage, tasks
from app.checks import Value
from app.db import Conn, tx
from app.routes.setup import apply_change
from app.routes.staff import invite
from app.setup import main as make_tables
from tests.ui.fake_data import COUNTS, FIELDS, FORMS, NAMES, PARTIES, STATIONS, picture

ELECTION = "example-2027"


def setup(c: Conn) -> None:
    places: list[tuple[str, Any]] = [
        ("counties", [{"code": "901", "name": "Mfano"}, {"code": "902", "name": "Mlima Mrefu"}]),
        ("constituencies", [{"code": "901", "name": "Mfano North", "county_code": "901"}]),
        ("wards", [{"code": "9001", "name": "Kijiji", "constituency_code": "901"}]),
        ("polling-stations", [{"code": s["code"], "ward_code": "9001", "centre_code": s["code"][10:13], "centre_name": s["name"],
                               "stream": s["stream"], "registered_voters": s["registered_voters"] + 700} for s in STATIONS.values()]),
        ("seats", [{"office": "president", "area_kind": "country", "area_code": "000", "form_type": "34A"},
                   {"office": "mca", "area_kind": "ward", "area_code": "9001", "form_type": "36A"}]),
        ("candidates", [{"office": o, "area_code": a, "ballot_order": n, "name": name, "party": PARTIES[n - 1]}
                        for o, a in (("president", "000"), ("mca", "9001")) for n, name in enumerate(NAMES, 1)])]
    for election, name in ((ELECTION, "Example general election 2027"), ("example-draft", "Example draft election")):
        apply_change(c, election, "election", {"name": name, "held_on": "2027-08-10"})
        for kind, rows in places:  # the draft has no empty county, so its setup check passes
            apply_change(c, election, kind, rows[:1] if kind == "counties" and election != ELECTION else rows)
    c.execute("UPDATE elections SET status = 'open' WHERE id = %s", (ELECTION,))
    c.execute("UPDATE seats SET opened_at = now() WHERE election_id = %s", (ELECTION,))
    late = [{"office": "mca", "area_code": "9001", "ballot_order": 9, "name": "Late Name Added", "party": None}]
    c.execute("INSERT INTO setup_changes (election_id, kind, payload, sent_by) VALUES (%s, 'candidates', %s, 'collector')",
              (ELECTION, Jsonb(late)))


def add_form(c: Conn, number: int) -> str:
    page = picture(number)
    data = cv2.imencode(".jpg", page)[1].tobytes()
    digest, key = storage.put_original(data, "image/jpeg")
    crops = {}
    for n, field in enumerate([*FIELDS, "total", *COUNTS]):
        crops[field] = f"derived/{digest}/rows/{field}.jpg"
        top = 260 + max(n - 1, 0) * 88
        storage.put(crops[field], cv2.imencode(".jpg", page[top - 10:top + 274, 40:1200], [cv2.IMWRITE_JPEG_QUALITY, 60])[1].tobytes(),
                    "image/jpeg")
    form = c.execute(
        """INSERT INTO forms (election_id, seat_id, form_type, station_id) SELECT s.election_id, s.id, '34A', st.id
           FROM seats s JOIN stations st USING (election_id)
           WHERE s.election_id = %s AND s.office = 'president' AND st.code = %s RETURNING id""",
        (ELECTION, STATIONS[str(number)]["code"])).fetchone()
    assert form
    version = c.execute(
        """INSERT INTO form_versions (sha256, storage_key, media_type, bytes, source_url, fetched_at, prep)
           VALUES (%s, %s, 'image/jpeg', %s, %s, %s, %s) RETURNING id""",
        (digest, key, len(data), "https://forms.iebc.or.ke/result_forms/live/example/F34A.PDF",
         datetime.now(UTC) - timedelta(hours=5), Jsonb({"crops": crops, "asks": crops, "page": key, "gate": True}))).fetchone()
    assert version
    settle.make_current(c, form["id"], version["id"])
    c.execute("UPDATE form_versions SET votes_status = 'preprocessed' WHERE id = %s", (version["id"],))
    return str(version["id"])


def clean(number: int) -> dict[str, Value]:
    """The form's numbers, all written and adding up, with the register the station has."""
    votes = [FORMS[f"frm_{number}"]["cells"][f].get("value") or 7 for f in FIELDS]
    rest = {"total": sum(votes), "valid": sum(votes), "registered": STATIONS[str(number)]["registered_voters"] + 700,
            "rejected": 4, "objected": 0, "disputed": 0}
    return {f: Value(str(n), n, "written") for f, n in {**dict(zip(FIELDS, votes, strict=True)), **rest}.items()}


def settle_form(c: Conn, version: str, number: int) -> None:
    if number % 3 == 0:
        task = settle.open_task(c, version, "whole_form", "whole_form", "doubt")
        assert task
        row = c.execute("SELECT answers_needed FROM tasks WHERE id = %s", (task,)).fetchone()
        assert row
        answer = {f: {"as_written": v.as_written, "value": v.value, "mark": v.mark} for f, v in clean(number).items()}
        for i in range(row["answers_needed"]):
            add_answer(c, task, answer, f"{version}-{i}")
        assert settle.settle_task(c, task, answer, "people", "Volunteers gave the same answer")
    else:
        for model in ("made-up-1", "made-up-2"):
            read = c.execute("""INSERT INTO readings (version_id, generation, pass, model, prompt_sha, images_sha, raw)
                                VALUES (%s, 1, 'first_pass', %s, 'p', 'i', '{"picture": "prepared"}') RETURNING id""", (version, model)).fetchone()
            assert read
            for f, v in clean(number).items():
                c.execute("INSERT INTO reading_values (reading_id, field, as_written, value, mark) VALUES (%s, %s, %s, %s, %s)",
                          (read["id"], f, v.as_written, v.value, v.mark))
        assert settle.settle_ai(c, version, 1, clean(number))


def helper(c: Conn, network: str, agent: str, right: int = 0, wrong: int = 0) -> tuple[str, str]:
    row = c.execute("INSERT INTO helpers (cookie_sha, known_right, known_wrong, trusted) VALUES (%s, %s, %s, %s) RETURNING id",
                    (uuid.uuid4().hex, right, wrong, right > 4 and wrong < 2)).fetchone()
    assert row
    visit = c.execute(
        """INSERT INTO helper_sessions (helper_id, network_sha, wide_sha, agent_sha, device)
           VALUES (%s, %s, %s, %s, 'Android phone') RETURNING id""", (row["id"], network, network, agent)).fetchone()
    assert visit
    return row["id"], visit["id"]


def add_answer(c: Conn, task: str, answer: dict[str, Any], who: str) -> None:
    person, visit = helper(c, f"net-{who}", f"agent-{who}", 9)
    c.execute("""INSERT INTO claims (task_id, helper_id, session_id, network_sha, state, expires_at, answer, counts, answered_at)
                 VALUES (%s, %s, %s, %s, 'answered', now(), %s, true, now())""", (task, person, visit, f"net-{who}", Jsonb(answer)))


def review_case(c: Conn, version: str, field: str, answers: list[str]) -> None:
    """A number people could not agree on, waiting for a reviewer, with a note that must show as plain text."""
    task = settle.open_task(c, version, "number", field, "report")
    assert task
    for i, text in enumerate(answers):
        add_answer(c, task, {field: tasks.typed_value("number", tasks.Typed(mark="written", as_written=text))}, f"{field}-{i}")
    c.execute("UPDATE tasks SET state = 'reviewer' WHERE id = %s", (task,))
    c.execute("""INSERT INTO reports (version_id, problem, field, note, reporter_sha, network_sha, task_id)
                 VALUES (%s, 'wrong_number', %s, '<b>I see 225</b>', %s, 'one-network', %s)""", (version, field, uuid.uuid4().hex, task))


def main() -> None:
    with psycopg.connect(f"{SERVER}/postgres", autocommit=True) as c:
        c.execute(f'DROP DATABASE IF EXISTS "{NAME}" WITH (FORCE)')
        c.execute(f'CREATE DATABASE "{NAME}"')
    make_tables()
    with tx() as t:
        setup(t)
        versions = {n: add_form(t, n) for n in range(1, 10)}
        for n in (1, 3, 4, 5, 6, 7, 8):
            settle_form(t, versions[n], n)
        for field in ("candidate_3", "candidate_4", "total"):
            settle.open_task(t, versions[2], "number", field, "doubt")
        settle.open_task(t, versions[9], "whole_form", "whole_form", "doubt")
        settle.reject_version(t, versions[8], "The photo shows a form for a different ward.", "reviewer")
        review_case(t, versions[4], "candidate_1", ["148", "149", "148"])
        review_case(t, versions[5], "candidate_4", ["151", "157"])
        for _ in range(6):
            helper(t, "one-network", "one-browser", 1, 7)
        t.execute("UPDATE settings SET value = '{\"normal\": 1, \"close_or_disputed\": 1}' WHERE key = 'reviewers_needed'")
    for handle, role, page in (("admin-one", "admin", "admin"), ("reviewer-one", "reviewer", "review")):
        print(f"{SITE}/{page}#invite={invite(handle, role)}")
    print("RUN", " ".join(f"{k}={v}" for k, v in ENV.items()), "uvicorn app.main:app --port 58111")


if __name__ == "__main__":
    main()
