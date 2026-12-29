"""Create the tables, queues, bucket and the restricted login of the API and workers. Runs as the owner of the database.
Safe to run again. There is no migration history before launch: after changing db/schema/, run
`docker compose down -v` and start again."""
import os
import time
from pathlib import Path

from psycopg import sql

from app import storage
from app.config import settings
from app.db import Conn, pool, tx
from app.jobs import queue

# Functions look in our own schema first, whatever search_path the caller sets. A backup cannot be restored without this:
# restoring runs with an empty search_path, and the checks on answers call functions of ours.
FIXED_PATH = """DO $$
DECLARE f regprocedure;
BEGIN
  FOR f IN SELECT oid FROM pg_proc WHERE pronamespace = 'public'::regnamespace AND prokind = 'f' LOOP
    EXECUTE format('ALTER FUNCTION %s SET search_path = public, pg_temp', f);
  END LOOP;
END $$"""


def restrict(c: Conn) -> None:
    """Create or update the login that the API and workers use, with only the rights in db/grants.sql."""
    user, password = os.environ.get("APP_DB_USER", "ourtally_app"), os.environ.get("APP_DB_PASSWORD", "")
    if not settings.local and min(len(password), len(c.info.password)) < 24:
        raise SystemExit("LOCAL is false, but APP_DB_PASSWORD or the owner's password is missing or under 24 characters")
    if not password:
        print("APP_DB_PASSWORD is not set: no restricted login was made")
        return
    if user == c.info.user:
        raise SystemExit("APP_DB_USER must not be the owner of the database")
    names = {"role": sql.Identifier(user), "db": sql.Identifier(c.info.dbname)}
    if not c.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (user,)).fetchone():
        c.execute(sql.SQL("CREATE ROLE {role}").format(**names))
    # Sent as a hash, so the password never reaches the server's log.
    secret = c.pgconn.encrypt_password(password.encode(), user.encode(), b"scram-sha-256").decode()
    c.execute(sql.SQL("ALTER ROLE {role} LOGIN PASSWORD {secret}").format(**names, secret=sql.Literal(secret)))
    # A new login has none of these. A hosted database refuses to have them named, so only one that is there is taken away.
    has = c.execute("""SELECT rolsuper AS "SUPERUSER", rolcreatedb AS "CREATEDB", rolcreaterole AS "CREATEROLE",
        rolreplication AS "REPLICATION", rolbypassrls AS "BYPASSRLS" FROM pg_roles WHERE rolname = %s""", (user,)).fetchone()
    for right in (name for name, on in (has or {}).items() if on):
        c.execute(sql.SQL("ALTER ROLE {role} " + "NO" + right).format(**names))
    c.execute(sql.SQL("ALTER ROLE {role} RESET ALL").format(**names))
    c.execute(sql.SQL("ALTER ROLE {role} IN DATABASE {db} RESET ALL").format(**names))
    c.execute(sql.SQL(Path("db/grants.sql").read_text()).format(**names))
    print("restricted login ready")


def main() -> None:
    with tx() as c:
        c.execute("SELECT pg_advisory_xact_lock(1)")
        ready = c.execute("SELECT to_regclass('elections') IS NOT NULL AS yes").fetchone()
        if not (ready and ready["yes"]):
            c.execute(queue.schema_manager.get_schema().encode())  # first: 9_pace.sql uses its types
            for file in sorted(Path("db/schema").glob("*.sql")):
                c.execute(file.read_bytes())
            print("tables and queues created")
        c.execute(FIXED_PATH)
        restrict(c)
    if not settings.s3_endpoint:
        print("S3_ENDPOINT is empty: no storage, so no photos and no forms")
        return
    for attempt in range(30):
        try:
            storage.ensure_bucket()
            print("bucket ready")
            return
        except Exception:
            if attempt == 29:
                raise
            time.sleep(1)


if __name__ == "__main__":
    try:
        main()
    finally:
        pool.close()
