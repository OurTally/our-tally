"""Check that nothing was changed behind our back: `python -m ops.verify [--expect SEQ_HASH]`

- Every row of the audit log carries the right hash, worked out here again, and none is missing.
- Every original file is in storage and still has the size and hash that were recorded when it arrived.

The chain cannot show that its newest rows were cut off, or that the owner of the database wrote all of it again. For
that, keep the last line this prints somewhere else, and give it to a later run with --expect."""
import argparse
import hashlib
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor

from botocore.exceptions import BotoCoreError, ClientError

from app import storage
from app.db import Conn, Row, pool, tx

START = "0" * 64
ROWS = """SELECT seq, to_char(at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') AS at, actor, action,
            detail::text AS detail, prev_hash, hash FROM audit_log ORDER BY seq"""


def audit_problems(c: Conn, expect: str = "") -> tuple[list[str], str]:
    """Returns the problems found, and the newest row as SEQ_HASH."""
    wrong: list[str] = []
    seq, before, seen = 0, START, expect in ("", f"0_{START}")
    with c.cursor("audit") as rows:
        for r in rows.execute(ROWS):
            if r["seq"] != seq + 1:
                wrong.append(f"audit log: row {seq + 1} is missing")
            text = "|".join([str(r["seq"]), r["at"], r["actor"], r["action"], r["detail"], r["prev_hash"]])
            if r["prev_hash"] != before or r["hash"] != hashlib.sha256(text.encode()).hexdigest():
                wrong.append(f"audit log: row {r['seq']} was changed")
            seq, before = r["seq"], r["hash"]
            seen |= expect == f"{seq}_{before}"
    if not seen:
        wrong.append(f"audit log: the expected row {expect} is not in it")
    return wrong, f"{seq}_{before}"


def file_problem(v: Row) -> str | None:
    try:
        data = storage.get(v["storage_key"])
    except (BotoCoreError, ClientError, RuntimeError) as e:
        return f"original {v['id']}: {e}"
    if (storage.sha256(data), len(data)) != (v["sha256"], v["bytes"]):
        return f"original {v['id']}: {v['storage_key']} is not the file that was recorded"
    return None


def file_problems(versions: list[Row]) -> Iterator[str]:
    with ThreadPoolExecutor(16) as workers:
        yield from filter(None, workers.map(file_problem, versions))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--expect", default="", metavar="SEQ_HASH", help="a row that must be in the audit log")
    expect = parser.parse_args().expect
    with tx() as c:
        wrong, newest = audit_problems(c, expect)
        versions = c.execute("SELECT id, storage_key, sha256, bytes FROM form_versions ORDER BY id").fetchall()
    pool.close()
    wrong += file_problems(versions)
    for problem in wrong:
        print("WRONG", problem)
    print(f"{newest.split('_')[0]} audit rows and {len(versions)} originals checked, {len(wrong)} problems")
    print(f"newest audit row: {newest}")
    sys.exit(bool(wrong))


if __name__ == "__main__":
    main()
