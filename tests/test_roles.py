"""The API and workers log in as a restricted role. Someone who takes them over must not be able to rewrite the record."""
import re
import secrets
import uuid
from pathlib import Path

import psycopg
import pytest
from role_kit import ROLE, attack, login

from app.db import audit, tx
from ops.verify import audit_problems

__all__ = ["login"]

FIXED = ("audit_log", "readings", "reading_values", "sightings", "corrections", "checked_numbers")


@pytest.fixture(scope="module")
def recorded(login: str) -> str:
    """One row in each table that must never change. Returns the version id."""
    version = f"ver_{uuid.uuid4().hex}"
    with tx() as c:
        c.execute("""INSERT INTO form_versions (id, sha256, storage_key, media_type, bytes, source_url, fetched_at)
                     VALUES (%s, %s, 'k', 'image/jpeg', 1, 'u', now())""", (version, secrets.token_hex(32)))
        c.execute("""WITH r AS (INSERT INTO readings (version_id, generation, pass, model, prompt_sha, images_sha, raw)
                       VALUES (%s, 1, 'first_pass', 'm', 'p', 'i', '{}') RETURNING id)
                     INSERT INTO reading_values (reading_id, field, value, mark) SELECT id, 'total', 5, 'written' FROM r""", (version,))
        c.execute("INSERT INTO sightings (version_id, source_url, fetched_at, sent_by) VALUES (%s, 'u', now(), 's')", (version,))
        c.execute("""INSERT INTO corrections (version_id, field, old, new, reason, decided_by)
                     VALUES (%s, 'total', '{}', '{}', 'r', 'people')""", (version,))
        audit(c, "test", "recorded", {})
    return version


# Tampering --------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("sql", [
    *(s.format(t) for t in FIXED for s in ("DELETE FROM {}", "TRUNCATE {}", "ALTER TABLE {} DISABLE TRIGGER ALL", "DROP TABLE {}",
                                           "CREATE TRIGGER t BEFORE INSERT ON {} EXECUTE FUNCTION never_change()")),
    "UPDATE audit_log SET actor = 'x'", "UPDATE readings SET raw = '{}'", "UPDATE reading_values SET value = 9",
    "UPDATE sightings SET source_url = 'x'", "UPDATE corrections SET reason = 'x'",
    "MERGE INTO audit_log a USING audit_log b ON a.seq = b.seq WHEN MATCHED THEN DELETE",
    "INSERT INTO audit_log (actor, action, detail) VALUES ('x', 'x', '{}') ON CONFLICT (seq) DO UPDATE SET actor = 'x'",
    # The original file and what it belongs to
    "DELETE FROM form_versions", "UPDATE form_versions SET sha256 = repeat('0', 64)", "UPDATE form_versions SET storage_key = 'x'",
    "UPDATE stations SET code = '004019009403002'", "UPDATE candidates SET ballot_order = 2",
    # Changing the rules
    "DROP TRIGGER audit_chain ON audit_log", "ALTER TABLE audit_log OWNER TO CURRENT_USER", "DROP FUNCTION never_change() CASCADE",
    "CREATE OR REPLACE FUNCTION never_change() RETURNS trigger LANGUAGE plpgsql AS 'BEGIN RETURN OLD; END'",
    "ALTER FUNCTION audit_chain() RESET search_path", "SET session_replication_role = replica", "CREATE TABLE mine (a int)",
    "CREATE RULE r AS ON INSERT TO audit_log DO INSTEAD NOTHING", "CREATE SCHEMA mine",
    "CREATE VIEW mine AS SELECT 1", "CREATE EVENT TRIGGER t ON ddl_command_start EXECUTE FUNCTION never_change()",
    # Shadowing what a trigger reads
    "CREATE TEMP TABLE audit_log (seq bigint, hash text)", "CREATE TEMP VIEW forms AS SELECT 1",
    "CREATE FUNCTION pg_temp.sha256(bytea) RETURNS bytea LANGUAGE sql AS 'SELECT $1'",
    # Becoming someone else, or reaching the server
    "SET ROLE ourtally", "SET SESSION AUTHORIZATION ourtally", "GRANT ourtally TO CURRENT_USER", "ALTER ROLE CURRENT_USER SUPERUSER",
    "CREATE ROLE other", "GRANT pg_write_all_data TO CURRENT_USER",
    "COPY audit_log TO PROGRAM 'cat'", "COPY audit_log TO '/tmp/x'", "SELECT pg_read_file('/etc/passwd')",
    "INSERT INTO audit_waiting (actor, action, detail) VALUES ('x', 'x', '{}')", "DELETE FROM audit_waiting", "SELECT * FROM audit_waiting",
    "CREATE EXTENSION dblink", "SELECT rolpassword FROM pg_authid",
    "INSERT INTO service_accounts (client_id, name, secret_hash, scopes) VALUES ('x', 'x', 'x', '{}')",
    "DELETE FROM settings", "DELETE FROM reports", "DELETE FROM tasks",
])
def test_the_login_cannot_tamper(login: str, recorded: str, sql: str) -> None:
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        attack(login, sql)


def test_the_login_removes_candidates_only_before_the_seat_opens(login: str) -> None:
    election = f"t-{uuid.uuid4().hex[:8]}"
    with tx() as c:
        c.execute("INSERT INTO elections (id, name, held_on, status) VALUES (%s, 'x', '2027-08-10', 'open')", (election,))
        c.execute("""WITH a AS (INSERT INTO areas (election_id, kind, code, name) VALUES (%(e)s, 'country', '000', 'A') RETURNING id),
                       s AS (INSERT INTO seats (election_id, office, area_id, station_form_type)
                             SELECT %(e)s, 'president', id, '34A' FROM a RETURNING id)
                     INSERT INTO candidates (seat_id, ballot_order, name) SELECT id, n, 'Ann' FROM s, generate_series(1, 2) n""", {"e": election})
    delete = f"DELETE FROM candidates WHERE seat_id IN (SELECT id FROM seats WHERE election_id = '{election}')"
    attack(login, f"{delete} AND ballot_order = 2")
    attack(login, f"UPDATE seats SET opened_at = now() WHERE election_id = '{election}'")
    with pytest.raises(psycopg.errors.CheckViolation, match="before the seat opens"):
        attack(login, delete)


def test_the_login_has_no_powers_that_a_new_table_or_function_could_add(login: str) -> None:
    with tx() as c:
        role = c.execute("""SELECT rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls AS powers,
              EXISTS (SELECT 1 FROM pg_auth_members WHERE member = r.oid) AS member,
              EXISTS (SELECT 1 FROM pg_class WHERE relowner = r.oid) OR EXISTS (SELECT 1 FROM pg_proc WHERE proowner = r.oid) AS owns
              FROM pg_roles r WHERE rolname = %s""", (ROLE,)).fetchone()
        assert role == {"powers": False, "member": False, "owns": False}
        tables = c.execute("""SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relkind IN ('r', 'v', 'm', 'p')
              AND (relowner <> (SELECT oid FROM pg_roles WHERE rolname = current_user) OR has_table_privilege(%(r)s, oid, 'TRUNCATE')
                OR has_table_privilege(%(r)s, oid, 'TRIGGER') OR has_table_privilege(%(r)s, oid, 'MAINTAIN')
                OR has_any_column_privilege(%(r)s, oid, 'REFERENCES')
                OR (relname = ANY(%(fixed)s) AND (has_any_column_privilege(%(r)s, oid, 'UPDATE') OR has_table_privilege(%(r)s, oid, 'DELETE'))))""",
              {"r": ROLE, "fixed": list(FIXED)}).fetchall()
        assert tables == []
        functions = c.execute("""SELECT proname FROM pg_proc WHERE pronamespace = 'public'::regnamespace
              AND NOT coalesce('search_path=public, pg_temp' = ANY(proconfig), false)""").fetchall()
        assert functions == []
        # These run with the owner's rights. As trigger functions they cannot be called, only fired by their own table.
        as_owner = c.execute("""SELECT proname, prorettype::regtype::text AS returns FROM pg_proc
              WHERE pronamespace = 'public'::regnamespace AND prosecdef ORDER BY 1""").fetchall()
        assert as_owner == [{"proname": n, "returns": "trigger"} for n in ("audit_chain", "audit_write")]
    with pytest.raises(psycopg.errors.FeatureNotSupported, match="only be called as triggers"):
        attack(login, "SELECT audit_write()")


def test_a_new_table_needs_a_decision(login: str) -> None:
    """Add its rights to db/grants.sql, or its name here when the app must not write to it."""
    with tx() as c:
        only_read = c.execute("""SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relkind IN ('r', 'v', 'm', 'p', 'f')
              AND NOT has_any_column_privilege(%(r)s, oid, 'INSERT') AND NOT has_any_column_privilege(%(r)s, oid, 'UPDATE')
              AND NOT has_table_privilege(%(r)s, oid, 'DELETE') ORDER BY 1""", {"r": ROLE}).fetchall()
    assert [t["relname"] for t in only_read] == ["audit_waiting", "counted_answers"]


def test_every_table_the_app_writes_to_is_in_the_grants(login: str) -> None:
    """The other tests run as the owner, so a missing right would first show up in the running app."""
    code = "\n".join(f.read_text() for f in Path("app").rglob("*.py") if f.name not in ("setup.py", "service_accounts.py"))
    writes = set(re.findall(r"(INSERT) INTO ([a-z_]+)|(UPDATE) ([a-z_]+)(?: (?:AS )?[a-z]+)?\s+SET|(DELETE) FROM ([a-z_]+)", code))
    with tx() as c:
        for found in writes:
            right, table = (x for x in found if x)
            check = "has_table_privilege" if right == "DELETE" else "has_any_column_privilege"
            allowed = c.execute(f"SELECT {check}(%s, %s, %s) AS yes", (ROLE, table, right)).fetchone()
            assert allowed and allowed["yes"], f"{right} on {table} is missing in db/grants.sql"
    assert len(writes) > 50


def test_a_made_up_audit_row_cannot_break_or_rewrite_the_chain(login: str, recorded: str) -> None:
    with psycopg.connect(login) as c:
        c.execute("SET search_path = pg_catalog")
        c.execute("""INSERT INTO public.audit_log (seq, at, actor, action, detail, prev_hash, hash)
                     VALUES (1, '2020-01-01', 'x', 'x', '{}', repeat('f', 64), repeat('f', 64))""")
    with tx() as c:
        assert audit_problems(c)[0] == []
        row = c.execute("SELECT seq, at > now() - interval '1 minute' AS fresh FROM audit_log ORDER BY seq DESC LIMIT 1").fetchone()
        assert row and row["seq"] > 1 and row["fresh"]


def test_an_owner_who_rewrites_the_log_is_found(recorded: str) -> None:
    """What ops/verify.py is for: a break-in that got past the restricted login."""
    with tx() as c:
        audit(c, "test", "first", {"n": 1})
        audit(c, "test", "last", {"n": 2})
    with tx() as c, c.transaction(force_rollback=True):
        clean, newest = audit_problems(c)
        assert clean == [] and audit_problems(c, newest)[0] == []
        c.execute("ALTER TABLE audit_log DISABLE TRIGGER audit_fixed")
        for change in ("UPDATE audit_log SET detail = '{\"n\": 9}' WHERE action = 'first'", "DELETE FROM audit_log WHERE action = 'first'",
                       "DELETE FROM audit_log WHERE action = 'last'"):
            with c.transaction(force_rollback=True):
                c.execute(change)
                assert audit_problems(c, newest)[0], change
