"""Object storage adapter.

The application only talks to the :class:`StorageBackend` interface.  Two
implementations ship with the project:

* :class:`S3Storage` – S3-compatible object storage via ``boto3``.  Works with
  SeaweedFS (local dev), AWS S3 and Cloudflare R2 by changing environment
  variables only (endpoint URL, region, credentials, bucket, addressing style).
* :class:`LocalStorage` – filesystem backend used by unit tests and offline dev.

Object keys are always POSIX-style relative paths such as
``audits/<audit-id>/source.ifc``.
"""

from __future__ import annotations

import shutil
import threading
from abc import ABC, abstractmethod
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import BinaryIO

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.core.config import Settings, get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)

CHUNK_SIZE = 1024 * 1024  # 1 MiB


class StorageError(RuntimeError):
    """Raised when an object storage operation fails."""


def _validate_key(key: str) -> str:
    normalized = str(PurePosixPath(key))
    if not normalized or normalized.startswith("/") or ".." in PurePosixPath(normalized).parts:
        raise ValueError(f"Invalid storage key: {key!r}")
    return normalized


class StorageBackend(ABC):
    """Minimal object storage interface shared by all backends."""

    @abstractmethod
    def put_bytes(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> None: ...

    @abstractmethod
    def put_file(self, key: str, path: Path, content_type: str = "application/octet-stream") -> None: ...

    @abstractmethod
    def get_bytes(self, key: str) -> bytes: ...

    @abstractmethod
    def open_stream(self, key: str) -> BinaryIO: ...

    @abstractmethod
    def download_to_file(self, key: str, path: Path) -> None: ...

    @abstractmethod
    def exists(self, key: str) -> bool: ...

    @abstractmethod
    def delete(self, key: str) -> None: ...

    @abstractmethod
    def check(self) -> None:
        """Raise :class:`StorageError` when the backend is not ready."""

    def ensure_ready(self) -> None:
        """Best-effort bootstrap (e.g. create the bucket). Backends may override."""
        return None

    def iter_bytes(self, key: str, chunk_size: int = CHUNK_SIZE) -> Iterator[bytes]:
        stream = self.open_stream(key)
        try:
            while chunk := stream.read(chunk_size):
                yield chunk
        finally:
            stream.close()


class LocalStorage(StorageBackend):
    """Filesystem-backed storage rooted at ``root``."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        path = (self.root / _validate_key(key)).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError(f"Storage key escapes root: {key!r}")
        return path

    def put_bytes(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)

    def put_file(self, key: str, path: Path, content_type: str = "application/octet-stream") -> None:
        target = self._path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)

    def get_bytes(self, key: str) -> bytes:
        try:
            return self._path(key).read_bytes()
        except FileNotFoundError as exc:
            raise StorageError(f"Object not found: {key}") from exc

    def open_stream(self, key: str) -> BinaryIO:
        try:
            return self._path(key).open("rb")
        except FileNotFoundError as exc:
            raise StorageError(f"Object not found: {key}") from exc

    def download_to_file(self, key: str, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copyfile(self._path(key), path)
        except FileNotFoundError as exc:
            raise StorageError(f"Object not found: {key}") from exc

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def check(self) -> None:
        if not self.root.is_dir():
            raise StorageError(f"Local storage directory missing: {self.root}")


class S3Storage(StorageBackend):
    """S3-compatible storage (SeaweedFS, AWS S3, Cloudflare R2, MinIO...)."""

    def __init__(self, settings: Settings) -> None:
        self.bucket = settings.s3_bucket
        self.auto_create_bucket = settings.s3_auto_create_bucket
        self.client = boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint_url or None,
            aws_access_key_id=settings.s3_access_key_id,
            aws_secret_access_key=settings.s3_secret_access_key,
            region_name=settings.s3_region,
            config=Config(
                signature_version="s3v4",
                s3={"addressing_style": settings.s3_addressing_style},
                retries={"max_attempts": 5, "mode": "standard"},
                connect_timeout=5,
                read_timeout=60,
                # SeaweedFS and R2 do not always implement the newest AWS checksums.
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
            ),
        )

    # -- helpers -----------------------------------------------------------
    def _raise(self, action: str, key: str | None, exc: Exception) -> StorageError:
        target = f"{self.bucket}/{key}" if key else self.bucket
        return StorageError(f"S3 {action} failed for {target}: {exc}")

    # -- interface ---------------------------------------------------------
    def put_bytes(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> None:
        key = _validate_key(key)
        try:
            self.client.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=content_type)
        except (ClientError, BotoCoreError) as exc:
            raise self._raise("put_object", key, exc) from exc

    def put_file(self, key: str, path: Path, content_type: str = "application/octet-stream") -> None:
        key = _validate_key(key)
        try:
            self.client.upload_file(
                str(path),
                self.bucket,
                key,
                ExtraArgs={"ContentType": content_type},
            )
        except (ClientError, BotoCoreError) as exc:
            raise self._raise("upload_file", key, exc) from exc

    def get_bytes(self, key: str) -> bytes:
        key = _validate_key(key)
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=key)
            return response["Body"].read()
        except (ClientError, BotoCoreError) as exc:
            raise self._raise("get_object", key, exc) from exc

    def open_stream(self, key: str) -> BinaryIO:
        key = _validate_key(key)
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=key)
            return response["Body"]
        except (ClientError, BotoCoreError) as exc:
            raise self._raise("get_object", key, exc) from exc

    def download_to_file(self, key: str, path: Path) -> None:
        key = _validate_key(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.client.download_file(self.bucket, key, str(path))
        except (ClientError, BotoCoreError) as exc:
            raise self._raise("download_file", key, exc) from exc

    def exists(self, key: str) -> bool:
        key = _validate_key(key)
        try:
            self.client.head_object(Bucket=self.bucket, Key=key)
            return True
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code in {"404", "NoSuchKey", "NotFound"}:
                return False
            raise self._raise("head_object", key, exc) from exc
        except BotoCoreError as exc:
            raise self._raise("head_object", key, exc) from exc

    def delete(self, key: str) -> None:
        key = _validate_key(key)
        try:
            self.client.delete_object(Bucket=self.bucket, Key=key)
        except (ClientError, BotoCoreError) as exc:
            raise self._raise("delete_object", key, exc) from exc

    def ensure_ready(self) -> None:
        if not self.auto_create_bucket:
            return
        try:
            self.client.head_bucket(Bucket=self.bucket)
            return
        except (ClientError, BotoCoreError):
            pass
        try:
            self.client.create_bucket(Bucket=self.bucket)
            logger.info("Created object storage bucket %s", self.bucket)
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code not in {"BucketAlreadyOwnedByYou", "BucketAlreadyExists"}:
                # Some S3 gateways return 409/501 on HEAD bucket; verify with a list call.
                logger.debug("create_bucket returned %s; verifying bucket access", code)
        try:
            self.client.list_objects_v2(Bucket=self.bucket, MaxKeys=1)
        except (ClientError, BotoCoreError) as exc:
            raise self._raise("head_bucket", None, exc) from exc

    def check(self) -> None:
        try:
            self.client.list_objects_v2(Bucket=self.bucket, MaxKeys=1)
        except (ClientError, BotoCoreError) as exc:
            raise self._raise("check", None, exc) from exc


@lru_cache
def get_storage() -> StorageBackend:
    """Return the process-wide storage backend selected by settings."""

    settings = get_settings()
    if settings.storage_backend == "local":
        return LocalStorage(settings.local_storage_dir)
    return S3Storage(settings)


def reset_storage_cache() -> None:
    """Clear the cached backend (used by tests)."""

    get_storage.cache_clear()


_bootstrap_lock = threading.Lock()
_bootstrapped = False


def ensure_storage_ready() -> None:
    """Idempotently prepare storage (create bucket / directory)."""

    global _bootstrapped
    if _bootstrapped:
        return
    with _bootstrap_lock:
        if _bootstrapped:
            return
        get_storage().ensure_ready()
        _bootstrapped = True


def reset_bootstrap_flag() -> None:
    global _bootstrapped
    _bootstrapped = False
