"""Everyone who uses the app over HTTP: the scraper, helpers, reviewers and the public. Each has a network and a browser."""
import hashlib
import json
import random
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar

import cbor2
import httpx
from cryptography.hazmat.primitives.asymmetric import ec
from webauthn.helpers import bytes_to_base64url

from tests.e2e import paper as paper_
from tests.e2e.paper import Paper
from tests.e2e.stack import SITE, Stack

START = datetime.now(UTC) - timedelta(days=2)
MARKS = {"": "blank", "-": "dash_only", "?": "unreadable"}
Row = dict[str, Any]


class Caller:
    crashes: ClassVar[list[str]] = []  # every reply that was a crash, from anyone

    def __init__(self, network: str, agent: str) -> None:
        self.network, self.agent, self.cookies = network, agent, dict[str, str]()
        self.web = httpx.Client(base_url=SITE, timeout=60)

    def send(self, method: str, path: str, **more: Any) -> httpx.Response:
        headers = {"X-Forwarded-For": self.network, "User-Agent": self.agent, **more.pop("headers", {})}
        if self.cookies:
            headers |= {"Cookie": "; ".join(f"{k}={v}" for k, v in self.cookies.items()), "Origin": SITE}
        reply = self.web.request(method, path, headers=headers, **more)
        for line in reply.headers.get_list("set-cookie"):  # they are "secure", which httpx does not send back over http
            name, _, value = line.split(";")[0].partition("=")
            self.cookies[name] = value
        self.web.cookies.clear()
        if reply.status_code >= 500:
            self.crashes.append(f"{method} {path}: {reply.status_code} {reply.text[:300]}")
        return reply

    def get(self, path: str) -> Any:
        reply = self.send("GET", path)
        assert reply.status_code == 200, f"{path}: {reply.status_code} {reply.text}"
        return reply.json()

    def post(self, path: str, body: Any, expect: tuple[int, ...] = (200, 201, 204)) -> Any:
        reply = self.send("POST", path, json=body)
        assert reply.status_code in expect, f"{path}: {reply.status_code} {reply.text}"
        return reply.json() if reply.content else None


class Scraper(Caller):
    def __init__(self, stack: Stack, election: str) -> None:
        super().__init__("198.51.100.7", "scraper")
        client_id, secret = stack.accounts["scraper"]
        self.eyes, self.clock, self.election = stack.eyes, 0, election
        reply = self.send("POST", "/oauth/token", data={"grant_type": "client_credentials"}, auth=(client_id, secret))
        self.token = {"Authorization": f"Bearer {reply.json()['access_token']}"}

    def put(self, path: str, body: Any) -> Any:
        reply = self.send("PUT", f"/elections/{self.election}{path}", json=body, headers=self.token)
        assert reply.status_code in (200, 202), reply.text
        return reply.json()

    def station(self, n: int, registered: int) -> Row:
        c = paper_.station_code(n)
        return {"code": c, "ward_code": paper_.WARD, "centre_code": c[10:13], "centre_name": paper_.CENTRE,
                "stream": int(c[13:]), "registered_voters": registered}

    def set_up(self, registers: list[int], candidates: int) -> None:
        self.put("", {"name": "Made-up election", "held_on": "2027-08-10"})
        self.put("/counties", [{"code": paper_.COUNTY, "name": "Mfano"}])
        self.put("/constituencies", [{"code": paper_.CONSTITUENCY, "name": "Mfano North", "county_code": paper_.COUNTY}])
        self.put("/wards", [{"code": paper_.WARD, "name": "Kijiji", "constituency_code": paper_.CONSTITUENCY}])
        self.put("/polling-stations", [self.station(n, r) for n, r in enumerate(registers)])
        self.put("/seats", [{"office": "mca", "area_kind": "ward", "area_code": paper_.WARD, "form_type": "36A"}])
        self.put("/candidates", [{"office": "mca", "area_code": paper_.WARD, "ballot_order": n, "name": name}
                                 for n, name in enumerate(paper_.NAMES[:candidates], 1)])

    def upload(self, paper: Paper, at: datetime | None = None, url: str = "") -> Row:
        """Each upload is seen a minute after the one before, unless `at` says otherwise."""
        self.eyes.add(paper)
        self.clock += 1
        when = at or START + timedelta(minutes=self.clock)
        while True:
            reply = self.send("POST", "/forms", headers=self.token, files={"file": ("form", paper.data)}, data={
                "sha256": paper.sha, "source_url": url or paper.url, "fetched_at": when.isoformat(), "election_id": self.election})
            if reply.status_code != 429:
                break
            time.sleep(0.3)
        assert reply.status_code in (200, 202), reply.text
        sent: Row = reply.json()
        found: Row = self.send("GET", f"/uploads/{sent['upload_id']}", headers=self.token).json()
        return found


def typed(text: str) -> dict[str, str]:
    return {"mark": MARKS[text], "as_written": ""} if text in MARKS else {"mark": "written", "as_written": text}


class Helper(Caller):
    """Looks at the pictures and types what is on the paper, unless `think` says to type something else."""

    def __init__(self, stack: Stack, n: int, twin_of: int | None = None) -> None:
        m = n if twin_of is None else twin_of
        super().__init__(f"203.0.{m}.9", f"Mozilla/5.0 (Linux; Android 1{m}) Mobile made-up-{m}")
        self.stack, self.eyes, self.n = stack, stack.eyes, n
        self.think: Callable[[str, str, str], str] = lambda sha, field, text: text
        self.answered = 0

    def start(self) -> "Helper":
        self.post("/helpers", {})
        return self

    def look(self, task: Row) -> dict[str, dict[str, str]]:
        """What this person types for each box, from the picture they were given. Empty if it was taken away."""
        close = task["close_up_url"] if task["kind"] == "number" else None
        picture = self.send("GET", close or task["whole_form_url"])
        if picture.status_code == 404 and close:  # no close-up for this one: use the whole form
            picture = self.send("GET", task["whole_form_url"])
        if picture.status_code != 200:
            return {}
        with self.stack.db() as c:
            row = c.execute("""SELECT v.sha256, v.storage_key, v.media_type, v.prep, t.field FROM claims k JOIN tasks t ON t.id = k.task_id
                               JOIN form_versions v ON v.id = t.version_id WHERE k.id = %s""", (task["claim_id"],)).fetchone()
        assert row
        sha, prep = row["sha256"], row["prep"]
        key = prep["asks"][row["field"]] if picture.url.path.endswith("/image") else row["storage_key"]
        if key == row["storage_key"] and row["media_type"] == "application/pdf":
            key = prep.get("page")  # None: marked before the workers made pictures of it
        assert key is None or self.eyes.same(picture.content, key), task
        paper = self.eyes.papers[sha]
        if task["kind"] == "whole_form":
            asked = [f["field"] for f in task["fields"]]
        else:
            assert task["kind"] != "number" or task["row_label"] is None, "a candidate's name could sway the reader"
            asked = [row["field"]]
        return {f: typed(self.think(sha, f, paper.cells[f])) for f in asked}

    def next(self) -> Row | None:
        reply = self.send("POST", "/tasks/next")
        assert reply.status_code in (200, 204, 429), reply.text
        return reply.json() if reply.status_code == 200 else None

    def answer(self, task: Row) -> bool:
        seen = self.look(task)
        if not seen:
            return False
        body = {"fields": seen} if task["kind"] == "whole_form" else next(iter(seen.values()))
        reply = self.send("POST", f"/claims/{task['claim_id']}/answer", json=body)
        assert reply.status_code in (200, 409, 429), reply.text
        self.answered += reply.status_code == 200
        return reply.status_code == 200

    def work(self) -> bool:
        """One task from start to end. False when there was none."""
        task = self.next()
        if task is not None:
            self.answer(task)
        return task is not None


class Staff(Caller):
    """Accepts an invite with a software passkey."""

    def __init__(self, stack: Stack, n: int, invite: str) -> None:
        super().__init__(f"192.0.2.{n + 1}", f"staff browser {n}")
        self.eyes = stack.eyes
        options = self.post("/staff/passkey/options", {"invite": invite})
        key, name = ec.generate_private_key(ec.SECP256R1()), hashlib.sha256(invite.encode()).digest()
        p = key.public_key().public_numbers()
        cose = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: p.x.to_bytes(32), -3: p.y.to_bytes(32)})
        auth = hashlib.sha256(b"127.0.0.1").digest() + b"\x45" + (1).to_bytes(4) + bytes(16) + len(name).to_bytes(2) + name + cose
        parts = {"attestationObject": cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth}),
                 "clientDataJSON": json.dumps({"type": "webauthn.create", "challenge": options["challenge"], "origin": SITE}).encode()}
        called = bytes_to_base64url(name)
        self.post("/staff/passkey", {"invite": invite, "credential": {
            "id": called, "rawId": called, "type": "public-key", "response": {k: bytes_to_base64url(v) for k, v in parts.items()}}})

    def open(self, election: str) -> None:
        """An admin says how many areas there are, checks the ballot order against what we sent, and opens the election."""
        path, why = f"/admin/elections/{election}", {"reason": "Checked against the paper."}
        assert self.send("POST", f"{path}/open", json=why).status_code == 409, "it opened before anyone checked it"
        self.post(f"{path}/expected-areas", {"areas": {"counties": 1, "constituencies": 1, "wards": 1}} | why)
        for seat in self.send("GET", f"{path}/ballot-order").json()["seats"]:
            assert [k["name"] for k in seat["candidates"]] == paper_.NAMES[:len(seat["candidates"])]
            self.post(f"{path}/ballot-order", {"seat_id": seat["seat_id"], "list_sha256": seat["list_sha256"]} | why)
        self.post(f"{path}/open", why)

    def review(self, not_usable: str = "") -> Row | None:
        """Decide one case from the picture of the whole form. Returns the case, or None when none is waiting."""
        reply = self.send("POST", "/reviews/next")
        assert reply.status_code in (200, 204), reply.text
        if reply.status_code == 204:
            return None
        found = self.send("GET", f"/reviews/{reply.json()['id']}")
        assert found.status_code == 200, found.text
        case: Row = found.json()
        paper = self.eyes.papers[min(self.eyes.find(self.send("GET", case["whole_form_url"]).content))[0]]
        texts = paper.cells | {"station": paper.code}
        read = {f["field"]: typed(texts[f["field"]]) for f in case["fields"]}
        body: Row = {"reason": not_usable or "Read again from the whole form."}
        body |= {"not_usable": True} if not_usable else {"fields": read} if case["kind"] == "whole_form" else next(iter(read.values()))
        done = self.send("POST", f"/reviews/{case['id']}/decision", json=body)
        assert done.status_code in (200, 409), done.text
        return case | {"reply": done.json()}


def everyone_works(helpers: list[Helper], rng: random.Random, after_each: Callable[[], Any] = lambda: None) -> None:
    """Helpers take turns until nobody is offered anything."""
    for _ in range(80):
        rng.shuffle(helpers)
        busy = False
        for h in helpers:
            if h.work():
                busy = True
                after_each()
        if not busy:
            return
    raise AssertionError("helpers never ran out of work")
