"""Elections, areas, seats, candidates and polling stations, without a single form, vote or volunteer: enough to look around
on a site that has none. `python -m app.seed save FILE` reads them from this database. `python -m app.seed` loads them from
storage, once, and only into a database without elections. It runs as the owner of the database."""
import io
import json
import sys
import zipfile
from pathlib import Path

from botocore.exceptions import ClientError
from psycopg import sql

from app import storage
from app.config import settings
from app.db import Conn, pool, tx

TABLES = ("elections", "areas", "seats", "candidates", "stations")  # each after those it points to
KEY = "seed/setup.zip"
OPENED = "opened"  # when each seat was opened. Apart, because no seat may arrive open: it needs its candidates first


def columns(c: Conn, table: str) -> sql.Composed:
    rows = c.execute("""SELECT attname FROM pg_attribute WHERE attrelid = %s::regclass AND attnum > 0 AND NOT attisdropped
                        AND attgenerated = '' AND (attrelid, attname) <> ('seats'::regclass, 'opened_at') ORDER BY attnum""", (table,)).fetchall()
    return sql.SQL(", ").join(sql.Identifier(r["attname"]) for r in rows)


def save(c: Conn) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for table in TABLES:
            ask = sql.SQL("COPY {} ({}) TO STDOUT (FORMAT csv, HEADER)").format(sql.Identifier(table), columns(c, table))
            with c.cursor().copy(ask) as rows:
                z.writestr(table, b"".join(bytes(part) for part in rows))
        opened = c.execute("SELECT id, opened_at FROM seats WHERE opened_at IS NOT NULL ORDER BY id").fetchall()
        z.writestr(OPENED, json.dumps({r["id"]: r["opened_at"].isoformat() for r in opened}))
    return out.getvalue()


def load(c: Conn, data: bytes) -> bool:
    c.execute("SELECT pg_advisory_xact_lock(2)")
    if c.execute("SELECT 1 FROM elections LIMIT 1").fetchone():
        return False
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for table in TABLES:
            # MATCH: a file from another version of the tables is refused, not guessed at.
            into = sql.SQL("COPY {} ({}) FROM STDIN (FORMAT csv, HEADER MATCH)").format(sql.Identifier(table), columns(c, table))
            with z.open(table) as file, c.cursor().copy(into) as copy:
                while part := file.read(1 << 16):
                    copy.write(part)
            if table != "elections":  # its ids are words
                c.execute(sql.SQL("SELECT setval(pg_get_serial_sequence({}, 'id'), (SELECT max(id) FROM {}))").format(table, sql.Identifier(table)))
        opened = z.read(OPENED).decode()
        # A seat opens only in an open election. One that is closed by now is open for this moment.
        closed = c.execute("""SELECT id, status::text FROM elections WHERE status <> 'open' AND id IN
                              (SELECT s.election_id FROM seats s JOIN jsonb_object_keys(%s::jsonb) k ON s.id = k::bigint)""", (opened,)).fetchall()
        for e in closed:
            c.execute("UPDATE elections SET status = 'open' WHERE id = %s", (e["id"],))
        c.execute("""UPDATE seats s SET opened_at = o.value::timestamptz FROM jsonb_each_text(%s::jsonb) o WHERE s.id = o.key::bigint""",
                  (opened,))
        for e in closed:
            c.execute("UPDATE elections SET status = %s::election_status WHERE id = %s", (e["status"], e["id"]))
    return True


def main() -> None:
    if sys.argv[1:2] == ["save"]:
        with tx() as c:
            c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            Path(sys.argv[2]).write_bytes(save(c))
        return
    if not settings.s3_endpoint:
        return
    with tx() as c:
        if c.execute("SELECT 1 FROM elections LIMIT 1").fetchone():
            return
    try:
        data = storage.get(KEY)
    except ClientError as e:
        if e.response["Error"]["Code"] != "NoSuchKey":
            raise
        print(f"no {KEY} in storage: the site starts empty")
        return
    with tx() as c:
        print("elections loaded" if load(c, data) else "there are elections already")


if __name__ == "__main__":
    try:
        main()
    finally:
        pool.close()
