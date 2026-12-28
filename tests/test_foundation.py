import hashlib
import uuid

import psycopg
import pytest

from app import storage
from app.db import audit, tx
from app.jobs import enqueue


def test_audit_log_is_a_chain_and_cannot_be_changed() -> None:
    with tx() as c:
        audit(c, "test", "one", {"a": 1})
        audit(c, "test", "two", {"b": "é"})
    with tx() as c:
        rows = c.execute(
            """SELECT *, detail::text AS d, to_char(at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') AS t
               FROM audit_log ORDER BY seq"""
        ).fetchall()
    before = "0" * 64
    for r in rows:
        assert r["prev_hash"] == before
        text = "|".join([str(r["seq"]), r["t"], r["actor"], r["action"], r["d"], before])
        before = r["hash"]
        assert before == hashlib.sha256(text.encode()).hexdigest()
    for sql in ("UPDATE audit_log SET actor = 'x'", "DELETE FROM audit_log", "TRUNCATE audit_log"):
        with pytest.raises(psycopg.errors.RaiseException), tx() as c:
            c.execute(sql)


def test_originals_are_never_overwritten() -> None:
    data = uuid.uuid4().bytes
    digest, key = storage.put_original(data, "image/jpeg")
    assert storage.put_original(data, "image/jpeg") == (digest, key)
    with pytest.raises(Exception, match="PreconditionFailed|412"):
        storage.client().put_object(Bucket=storage.settings.s3_bucket, Key=key, Body=b"changed", IfNoneMatch="*")
    assert storage.get(key) == data


def test_a_job_is_added_with_the_change_or_not_at_all() -> None:
    def waiting() -> int:
        with tx() as c:
            row = c.execute("SELECT count(*) AS n FROM procrastinate_jobs WHERE args->>'version_id' = 'ver_t'").fetchone()
            assert row
            return int(row["n"])

    with pytest.raises(ZeroDivisionError), tx() as c:
        enqueue(c, "preprocess", "ver_t", 1)
        raise ZeroDivisionError
    assert waiting() == 0
    for _ in range(2):
        with tx() as c:
            enqueue(c, "preprocess", "ver_t", 1)
    assert waiting() == 1


def test_blank_is_never_a_number() -> None:
    with tx() as c:
        c.execute("INSERT INTO elections (id, name, held_on) VALUES ('t-blank', 't', '2027-08-10')")
        c.execute("""INSERT INTO form_versions (id, sha256, storage_key, media_type, bytes, source_url, fetched_at)
                     VALUES ('ver_blank', repeat('a', 64), 'k', 'image/jpeg', 1, 'u', now())""")
    with pytest.raises(psycopg.errors.CheckViolation), tx() as c:
        c.execute("""INSERT INTO field_results (version_id, field, value, mark, settled_by)
                     VALUES ('ver_blank', 'total', 0, 'blank', 'ai')""")
