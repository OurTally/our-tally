"""Reviewers and admins who sign in with a passkey, and forms on neighbouring stations."""
import hashlib
import json
from typing import Any

import cbor2
from crowd_kit import SITE, number, one, sql, version
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from webauthn.helpers import bytes_to_base64url

from app import storage
from app.db import Row
from app.main import app
from app.routes import staff


class Passkey:
    """A software security key."""

    def __init__(self) -> None:
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.id, self.count = hashlib.sha256(str(next(number)).encode()).digest(), 0

    def _data(self, kind: str, options: Row, origin: str) -> bytes:
        return json.dumps({"type": kind, "challenge": options["challenge"], "origin": origin}).encode()

    def _auth(self, flags: int) -> bytes:
        self.count += 1
        return hashlib.sha256(b"testserver").digest() + bytes([flags]) + self.count.to_bytes(4)

    def create(self, options: Row) -> Row:
        n = self.key.public_key().public_numbers()
        cose = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: n.x.to_bytes(32), -3: n.y.to_bytes(32)})
        auth = self._auth(0x45) + bytes(16) + len(self.id).to_bytes(2) + self.id + cose
        return self._reply({"attestationObject": cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth})},
                           self._data("webauthn.create", options, SITE))

    def get(self, options: Row, origin: str = SITE) -> Row:
        data, auth = self._data("webauthn.get", options, origin), self._auth(0x05)
        signed = self.key.sign(auth + hashlib.sha256(data).digest(), ec.ECDSA(hashes.SHA256()))
        return self._reply({"authenticatorData": auth, "signature": signed}, data)

    def _reply(self, parts: dict[str, bytes], data: bytes) -> Row:
        response = {k: bytes_to_base64url(v) for k, v in (parts | {"clientDataJSON": data}).items()}
        name = bytes_to_base64url(self.id)
        return {"id": name, "rawId": name, "type": "public-key", "response": response}


class Person:
    def __init__(self, role: str = "reviewer") -> None:
        n = next(number)
        self.handle, self.passkey = f"person-{n}", Passkey()
        self.web = TestClient(app, base_url=SITE, client=(f"10.250.{n & 255}.1", 1), headers={"origin": SITE})
        self.invite = staff.invite(self.handle, role)
        options = self.web.post("/staff/passkey/options", json={"invite": self.invite}).json()
        self.credential = self.passkey.create(options)
        reply = self.web.post("/staff/passkey", json={"invite": self.invite, "credential": self.credential})
        assert (reply.status_code, reply.json()) == (201, {"role": role}), reply.text
        cookie = reply.headers["set-cookie"].lower()
        assert "httponly" in cookie and "secure" in cookie and "samesite=strict" in cookie
        self.id = one("SELECT id FROM staff WHERE handle = %s", self.handle)

    def sign_in(self, origin: str = SITE) -> Any:
        options = self.web.post("/staff/session/options").json()
        return self.web.post("/staff/session", json={"credential": self.passkey.get(options, origin)})

    def decide(self, case: str, **body: Any) -> Any:
        return self.web.post(f"/reviews/{case}/decision", json={"reason": "I read it twice", **body})


def form_of(version_id: str) -> str | None:
    rows = sql("SELECT id FROM forms WHERE current_version_id = %s", version_id)
    return rows[0]["id"] if rows else None


def code_of(version_id: str) -> str:
    return str(one("SELECT s.code FROM form_versions v JOIN forms f ON f.id = v.form_id JOIN stations s ON s.id = f.station_id WHERE v.id = %s", version_id))


def station_beside(version_id: str, stream: int) -> str:
    """One more station in the same ward. Returns its code."""
    code = f"0010010001001{stream:02}"
    sql("""INSERT INTO stations (election_id, ward_id, code, centre_code, centre_name, stream, registered_voters)
           SELECT s.election_id, s.ward_id, %s, '001', 'School', %s, 500 FROM form_versions v JOIN forms f ON f.id = v.form_id
           JOIN stations s ON s.id = f.station_id WHERE v.id = %s""", code, stream, version_id)
    return code


def form_beside(version_id: str, stream: int) -> str:
    code = station_beside(version_id, stream)
    f = one("""INSERT INTO forms (election_id, seat_id, form_type, station_id) SELECT f.election_id, f.seat_id, '34A', s.id
               FROM form_versions v JOIN forms f ON f.id = v.form_id JOIN stations s ON s.election_id = f.election_id AND s.code = %s
               WHERE v.id = %s RETURNING id""", code, version_id)
    return version(f, f"form beside {next(number)}".encode())


def lost_file(url: str = "u") -> str:
    """A file nobody could match to a station."""
    digest, key = storage.put_original(f"form lost {next(number)}".encode(), "image/jpeg")
    return str(one("""INSERT INTO form_versions (sha256, storage_key, media_type, bytes, source_url, fetched_at)
                      VALUES (%s, %s, 'image/jpeg', 1, %s, now()) RETURNING id""", digest, key, url))


def only_open(version_id: str) -> None:
    sql("UPDATE elections SET status = 'closed' WHERE status = 'open'")
    sql("UPDATE elections SET status = 'open' WHERE id = (SELECT f.election_id FROM form_versions v JOIN forms f ON f.id = v.form_id WHERE v.id = %s)", version_id)


def review_station(person: Person, version_id: str, code: str) -> Any:
    task = one("SELECT id FROM tasks WHERE version_id = %s AND field = 'station' AND state = 'reviewer'", version_id)
    sql("INSERT INTO review_cases (task_id, staff_id) VALUES (%s, %s)", task, person.id)
    return person.decide(task, mark="written", as_written=code)
