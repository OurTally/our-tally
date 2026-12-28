"""Create the tables, queues and bucket. Safe to run again. There is no migration history before launch:
after changing db/schema.sql, run `docker compose down -v` and start again."""
import time
from pathlib import Path

from app import storage
from app.db import tx
from app.jobs import queue


def main() -> None:
    with tx() as c:
        c.execute("SELECT pg_advisory_xact_lock(1)")
        ready = c.execute("SELECT to_regclass('elections') IS NOT NULL AS yes").fetchone()
        if not (ready and ready["yes"]):
            c.execute(Path("db/schema.sql").read_bytes())
            c.execute(queue.schema_manager.get_schema().encode())
            print("tables and queues created")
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
    main()
