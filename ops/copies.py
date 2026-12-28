"""Files in the second storage place, which should be in another account. Used by backup.sh and restore.sh.

  python -m ops.copies out          copy there every file it does not have yet
  python -m ops.copies back         copy back every file our own storage does not have
  python -m ops.copies save NAME    store standard input as NAME
  python -m ops.copies fetch NAME   write NAME to standard output
  python -m ops.copies latest       print the name of the newest database backup

Originals are checked against the hash in their name and never overwritten. Files made from them, such as close-ups, are
copied too: making them again would mean paying for every AI reading again."""
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import TYPE_CHECKING

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from app import storage
from app.config import settings

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

type Place = tuple["S3Client", str]  # a client and its bucket


def second_place() -> Place:
    e = os.environ
    client = boto3.client(
        "s3", endpoint_url=e["BACKUP_S3_ENDPOINT"], aws_access_key_id=e["BACKUP_S3_ACCESS_KEY"],
        aws_secret_access_key=e["BACKUP_S3_SECRET_KEY"], region_name=e.get("BACKUP_S3_REGION") or "us-east-1",
        config=Config(s3={"addressing_style": "path"}, retries={"max_attempts": 4, "mode": "standard"},
                      max_pool_connections=16))
    return client, e["BACKUP_S3_BUCKET"]


def files(place: Place, prefix: str = "") -> dict[str, datetime]:
    client, bucket = place
    pages = client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix)
    return {o["Key"]: o["LastModified"] for page in pages for o in page.get("Contents", [])}


def copy(source: Place, target: Place) -> bool:
    """Copy what is missing. False if a file could not be copied; the others still are."""
    there = files(target)
    missing = [
        key for key, changed in files(source).items()
        if not key.startswith("db/") and (key not in there or (not key.startswith("originals/") and changed > there[key]))
    ]

    def one(key: str) -> bool:
        try:
            got = source[0].get_object(Bucket=source[1], Key=key)
            data, kind = got["Body"].read(), got["ContentType"]
            if not key.startswith("originals/"):
                target[0].put_object(Bucket=target[1], Key=key, Body=data, ContentType=kind)
                return True
            if storage.sha256(data) != key.split("/")[1].split(".")[0]:
                raise ValueError("it does not match its hash")
            target[0].put_object(Bucket=target[1], Key=key, Body=data, ContentType=kind, IfNoneMatch="*")
        except (ClientError, ValueError) as e:
            print(f"NOT COPIED {key}: {e}", file=sys.stderr)
            return False
        return True

    with ThreadPoolExecutor(16) as pool:
        done = list(pool.map(one, missing))
    print(f"{sum(done)} files copied, {len(done) - sum(done)} failed, {len(there)} were already there", file=sys.stderr)
    return all(done)


def main() -> None:
    ours, second = (storage.client(), settings.s3_bucket), second_place()
    client, bucket = second
    match sys.argv[1:]:
        case ["out"]:
            sys.exit(not copy(ours, second))
        case ["back"]:
            sys.exit(not copy(second, ours))
        case ["save", name]:
            client.upload_fileobj(sys.stdin.buffer, bucket, name)
        case ["fetch", name]:
            client.download_fileobj(bucket, name, sys.stdout.buffer)
        case ["latest"]:
            print(max(files(second, "db/"), default="") or sys.exit("there is no database backup"))
        case _:
            sys.exit(__doc__)


if __name__ == "__main__":
    main()
