"""Private original PDFs. The database document ID is the stable R2 key."""

from contextlib import closing, contextmanager
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from uuid import UUID

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.core.config import settings
from app.core.paths import documents_dir


class StorageUnavailable(RuntimeError):
    """The object store is configured but could not serve the request."""


class InvalidRange(ValueError):
    pass


def enabled() -> bool:
    return bool(settings.r2_bucket)


@lru_cache(maxsize=1)
def _client(endpoint: str, access_key: str, secret_key: str):
    return boto3.client(
        "s3", endpoint_url=endpoint, region_name="auto",
        aws_access_key_id=access_key, aws_secret_access_key=secret_key,
        config=Config(
            signature_version="s3v4", connect_timeout=5, read_timeout=60,
            retries={"mode": "standard", "total_max_attempts": 3},
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        ),
    )


def _request(operation, document_id, **kwargs):
    endpoint = urlsplit(settings.r2_endpoint_url)
    access_key = settings.r2_access_key_id.get_secret_value()
    secret_key = settings.r2_secret_access_key.get_secret_value()
    if (endpoint.scheme != "https" or not (endpoint.hostname or "").endswith(".r2.cloudflarestorage.com")
            or endpoint.username or endpoint.password or endpoint.path not in ("", "/")
            or endpoint.query or endpoint.fragment or not access_key or not secret_key):
        raise StorageUnavailable("Original PDF storage is not configured correctly")
    key = f"original-pdfs/{UUID(str(document_id))}.pdf"
    try:
        client = _client(settings.r2_endpoint_url, access_key, secret_key)
        return getattr(client, operation)(Bucket=settings.r2_bucket, Key=key, **kwargs)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code")
        if code in {"404", "NoSuchKey", "NotFound"} and operation in {"head_object", "get_object"}:
            return None
        if code == "InvalidRange" and operation == "get_object" and "Range" in kwargs:
            raise InvalidRange from None
        raise StorageUnavailable(f"Original PDF storage could not complete {operation}") from None
    except BotoCoreError:
        raise StorageUnavailable(f"Original PDF storage could not complete {operation}") from None


def store(document_id, source: Path) -> None:
    with source.open("rb") as file:
        _request("put_object", document_id, Body=file, ContentLength=source.stat().st_size,
                 ContentType="application/pdf")


def remote_exists(document_id) -> bool:
    return enabled() and _request("head_object", document_id) is not None


def delete(document_id) -> None:
    if enabled():
        _request("delete_object", document_id)


def download(document_id, byte_range: str | None = None):
    if enabled():
        return _request("get_object", document_id, **({"Range": byte_range} if byte_range else {}))
    return None


@contextmanager
def local_copy(document_id, *local_candidates: Path):
    """Borrow an existing file or download a temporary copy for a path-based reader."""
    for candidate in local_candidates:
        if candidate.is_file():
            yield candidate
            return
    result = download(document_id)
    if result is None:
        yield None
        return

    with TemporaryDirectory(prefix=".r2-pdf-", dir=documents_dir()) as folder:
        path = Path(folder) / f"{UUID(str(document_id))}.pdf"
        with closing(result["Body"]) as body, path.open("wb") as file:
            for chunk in body.iter_chunks(chunk_size=1024 * 1024):
                file.write(chunk)
        yield path
