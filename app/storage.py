"""S3 storage. Originals are named by their hash and never overwritten."""
import hashlib
from functools import cache
from typing import TYPE_CHECKING

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from app.config import settings

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

EXTENSIONS = {"image/jpeg": "jpg", "image/png": "png", "application/pdf": "pdf"}


@cache
def client() -> "S3Client":
    return boto3.client(
        "s3",
        endpoint_url=settings.s3_endpoint,
        aws_access_key_id=settings.s3_access_key,
        aws_secret_access_key=settings.s3_secret_key,
        region_name=settings.s3_region,
        # Storage that hangs must not keep requests waiting for minutes. The jobs try again by themselves.
        config=Config(s3={"addressing_style": "path"}, connect_timeout=3, read_timeout=20,
                      retries={"total_max_attempts": 2, "mode": "standard"}),
    )


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def name_of(data: bytes, media_type: str) -> tuple[str, str]:
    digest = sha256(data)
    return digest, f"originals/{digest}.{EXTENSIONS[media_type]}"


def put_original(data: bytes, media_type: str) -> tuple[str, str]:
    """Store exact bytes once. Returns (sha256, key)."""
    digest, key = name_of(data, media_type)
    try:
        client().put_object(Bucket=settings.s3_bucket, Key=key, Body=data, ContentType=media_type, IfNoneMatch="*")
    except ClientError as e:
        if e.response["ResponseMetadata"]["HTTPStatusCode"] != 412:  # 412: we already have it
            raise
        get(key)  # fails if what is stored is damaged
    return digest, key


def put(key: str, data: bytes, media_type: str) -> None:
    """Store a file that can be rebuilt, such as a crop."""
    if key.startswith("originals/"):
        raise ValueError("originals are written only by put_original")
    client().put_object(Bucket=settings.s3_bucket, Key=key, Body=data, ContentType=media_type)


def get(key: str) -> bytes:
    data = client().get_object(Bucket=settings.s3_bucket, Key=key)["Body"].read()
    if key.startswith("originals/") and sha256(data) != key.split("/")[1].split(".")[0]:
        raise RuntimeError(f"stored file does not match its hash: {key}")
    return data


def ensure_bucket() -> None:
    try:
        client().head_bucket(Bucket=settings.s3_bucket)
    except ClientError:
        client().create_bucket(Bucket=settings.s3_bucket)
